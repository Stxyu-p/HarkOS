"""Browser mutating classification and dispatch for hark tools."""

from __future__ import annotations

from functools import wraps
import re
import threading
from typing import Any, Callable, Optional

from hark.tools.registry import noop_emit as _noop_emit

_BROWSER_LOCK = threading.RLock()
_INT_FIELDS: dict[str, tuple[str, str]] = {
    "limit": ("limit must be a whole number, for example 4000.", "read/snapshot limit"),
    "amount": ("amount must be a whole number, for example 600.", "scroll amount"),
    "index": ("index must be a whole number, for example 1.", "media index"),
    "ref": ("ref must be the integer ref number from the latest snapshot.", "browser ref"),
}


def _int_arg(value: Any) -> Optional[int]:
    """Return a whole-number argument, or None when the caller sent a non-number."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _int_arg_error(field: str) -> dict[str, Any]:
    """Human-readable invalid-number result for one browser field."""
    message = _INT_FIELDS[field][0]
    return {"error": message, "code": "invalid_arg"}


def _ref_label_mutating(ref: Any) -> bool:
    """Mutating when the snapshot label looks state-changing (Delete/Publish/...)."""
    try:
        from hark.llm.router import SMART_ROUTER
        from hark.tools import browser as web
        label = str(web.SESSION.label_for_ref(ref) or "").strip()
        url = str(web.SESSION.active_tab_url or "")
        return bool(SMART_ROUTER.classify_browser_click(label, url))
    except Exception:
        return True


def _valid_media_actions() -> Any:
    """Single source of truth for media actions (defined in the browser engine)."""
    from hark.tools.browser import _MEDIA_ACTIONS
    return _MEDIA_ACTIONS


def _valid_actions() -> Any:
    """Single source of truth for browser actions (defined in the browser engine)."""
    from hark.tools.browser import VALID_BROWSER_ACTIONS
    return VALID_BROWSER_ACTIONS


def _browser_mutating(args: dict[str, Any], _ctx: dict[str, Any]) -> bool:
    """Classify browser actions: reads/navigation/media control are free; fill and state-changing clicks park in confirm mode."""
    action = str(args.get("action") or "snapshot").strip().lower()
    if action == "media_action":
        action = "media_tab"
    if action not in _valid_actions():
        return True
    if action in ("open", "read", "scroll", "tabs", "switch_tab", "snapshot", "close", "media_tab", "back", "forward", "reload", "new_tab", "close_tab"):
        return False
    if action == "fill":
        ref = args.get("ref")
        text = args.get("text")
        if ref in (None, "") or text in (None, ""):
            return False
        return _int_arg(ref) is not None
    if action == "select":
        ref = args.get("ref")
        text = args.get("text")
        if ref in (None, "") or text in (None, ""):
            return False
        return _int_arg(ref) is not None
    if action in ("click", "press"):
        ref = args.get("ref")
        if ref in (None, ""):
            return False
        if _int_arg(ref) is None:
            return False
        return _ref_label_mutating(ref)
    return False


def _serialize_browser(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Run the wrapped browser call while holding the browser lock."""
    @wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with _BROWSER_LOCK:
            return fn(*args, **kwargs)
    return wrapped


def _open_instead(raw: str) -> str:
    """What to call when browser open is handed something that is not http(s)."""
    text = str(raw or "").strip()
    if not text:
        return "browser open needs url=<http(s) url or bare domain>. To launch an app or a local file use act(action='open', target=<app name or path>)."
    if re.match(r"^(file:|[a-zA-Z]:[\\/]|\\\\|/)", text):
        return ("browser cannot open local paths. Use act(action='open', target=<path>) to open it in its app, "
                "or files(action='read', path=<path>) to read the text here.")
    return ("Pass a full http(s) url or a bare domain (example.com). "
            "To launch a local app or file use act(action='open', target=<app name or path>).")


@_serialize_browser
def v3_browser(
    args: dict[str, Any],
    _context: Optional[dict[str, Any]] = None,
    *,
    emit_progress_fn: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """Dispatch one browser action to the shared Playwright session."""
    from hark.tools import browser as web
    from hark.tools.browser import normalize_http_url

    emit = emit_progress_fn if callable(emit_progress_fn) else _noop_emit
    action = str(args.get("action") or "snapshot").strip().lower()
    if action == "media_action":
        action = "media_tab"
    emit("browser", f"browser.{action}", str(args.get("url") or args.get("media_action") or args.get("ref") or "")[:80], pct=30)
    normalized_open_url = None
    if action == "open":
        raw = str(args.get("url") or "").strip()
        normalized_open_url, uerr = normalize_http_url(raw)
        if uerr or not normalized_open_url:
            return {"error": (uerr or "open needs an http(s) url.") + " " + _open_instead(raw)}

    if action == "close":
        with _BROWSER_LOCK:
            try:
                result = web.SESSION.close()
            except Exception as exc:
                return {"error": f"browser close failed: {type(exc).__name__}: {exc}"}
            return result

    try:
        if action == "tabs":
            res = web.SESSION.tabs()
        elif action == "switch_tab":
            target = str(args.get("tab") or args.get("url") or args.get("query") or "")
            res = web.SESSION.switch_tab(target)
        elif action == "media_tab":
            media_act = str(args.get("media_action") or "status").strip().lower()
            valid_media = _valid_media_actions()
            if media_act not in valid_media:
                return {
                    "error": f"media_action must be one of: {', '.join(sorted(valid_media))}.",
                    "code": "invalid_arg",
                }
            media_kwargs = {
                "query": str(args.get("query") or ""),
                "seek": str(args.get("seek") or ""),
                "index": args.get("index"),
                "site": str(args.get("site") or "auto"),
            }
            res = web.SESSION.media_tab(media_act, **media_kwargs)
        elif action == "open":
            res = web.SESSION.open(normalized_open_url)
        elif action == "read":
            if args.get("limit") in (None, ""):
                lim = 4000
            else:
                lim = _int_arg(args.get("limit"))
                if lim is None:
                    return _int_arg_error("limit")
            res = web.SESSION.read(lim)
        elif action == "scroll":
            if args.get("amount") in (None, ""):
                amt = 600
            else:
                amt = _int_arg(args.get("amount"))
                if amt is None:
                    return _int_arg_error("amount")
            d = str(args.get("direction") or "down")
            res = web.SESSION.scroll(d, amt)
        elif action == "snapshot":
            if args.get("limit") in (None, ""):
                lim = 60
            else:
                lim = _int_arg(args.get("limit"))
                if lim is None:
                    return _int_arg_error("limit")
            res = web.SESSION.snapshot(lim)
        elif action == "click":
            if args.get("ref") is None:
                return {"error": "ref is required: the number the last snapshot returned."}
            ref_int = _int_arg(args.get("ref"))
            if ref_int is None:
                return _int_arg_error("ref")
            res = web.SESSION.click(ref_int)
        elif action == "fill":
            if args.get("ref") is None:
                return {"error": "ref is required: the number the last snapshot returned."}
            ref_int = _int_arg(args.get("ref"))
            if ref_int is None:
                return _int_arg_error("ref")
            res = web.SESSION.fill(ref_int, str(args.get("text") or ""))
        elif action == "select":
            if args.get("ref") is None:
                return {"error": "ref is required: the number the last snapshot returned."}
            ref_int = _int_arg(args.get("ref"))
            if ref_int is None:
                return _int_arg_error("ref")
            res = web.SESSION.select(ref_int, str(args.get("text") or ""))
        elif action == "press":
            key = str(args.get("key") or "").strip()
            if not key:
                return {"error": "key is required for press, for example 'Enter' or 'Escape'."}
            ref_raw = args.get("ref")
            if ref_raw in (None, ""):
                res = web.SESSION.press(key)
            else:
                ref_int = _int_arg(ref_raw)
                if ref_int is None:
                    return _int_arg_error("ref")
                res = web.SESSION.press(key, ref=ref_int)
        elif action == "back":
            res = web.SESSION.back()
        elif action == "forward":
            res = web.SESSION.forward()
        elif action == "reload":
            res = web.SESSION.reload()
        elif action == "new_tab":
            raw = str(args.get("url") or "").strip()
            tab_url = ""
            if raw:
                tab_url, uerr = normalize_http_url(raw)
                if uerr or not tab_url:
                    return {"error": (uerr or "new_tab url must be http(s).") + " " + _open_instead(raw)}
            res = web.SESSION.new_tab(tab_url)
        elif action == "close_tab":
            res = web.SESSION.close_tab(str(args.get("tab") or args.get("url") or args.get("query") or ""))
        else:
            return {"error": "browser action must be open, read, scroll, tabs, switch_tab, snapshot, click, fill, press, select, back, forward, reload, new_tab, close_tab, media_tab, or close."}
    except Exception as exc:
        if isinstance(exc, (web.BrowserActionRejected, web.BrowserActionOutcomeUnknown)):
            result = exc.as_result()
            result["error"] = f"browser {action} failed: {type(exc).__name__}: {exc}"
            return result
        return {"error": f"browser {action} failed: {type(exc).__name__}: {exc}"}
    emit("browser", f"browser.{action}", "done", pct=100, status="error" if "error" in res else "done")
    return res
