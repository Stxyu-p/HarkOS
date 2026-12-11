"""Browser provider selection, mutating classification, and dispatch for hark tools."""

from __future__ import annotations

from functools import wraps
import re
import threading
from typing import Any, Callable, Optional

_BROWSER_PROVIDER_ATTR = "_hark_browser_provider"
_BROWSER_PROVIDER_LOCK = threading.RLock()
_BSK_ONLY_BROWSER_ACTIONS = frozenset({"tabs", "switch_tab", "media_tab"})


def _noop_emit(*_args: Any, **_kwargs: Any) -> None:
    return None


def _browser_mutating(args: dict[str, Any], _ctx: dict[str, Any]) -> bool:
    """Classify browser actions: reads/navigation/media control are free; fill and state-changing clicks park in confirm mode."""
    action = str(args.get("action") or "snapshot").strip().lower()
    if action == "media_action":
        action = "media_tab"
    if action in ("open", "read", "scroll", "tabs", "switch_tab", "snapshot", "close", "media_tab"):
        return False
    if action == "fill":
        return True
    if action == "click":
        try:
            from hark.llm.router import SMART_ROUTER
            from hark.tools import browser as web
            from hark.tools.bsk_driver import BSK_DRIVER
            ref = args.get("ref")
            provider = getattr(web.SESSION, _BROWSER_PROVIDER_ATTR, None)
            label = ""
            url = ""
            if provider != "bsk":
                label = str(web.SESSION.label_for_ref(ref) or "").strip()
            if not label and provider != "playwright":
                label = str(BSK_DRIVER.label_for_ref(ref) or "").strip()
                url = BSK_DRIVER.active_tab_url
            return bool(SMART_ROUTER.classify_browser_click(label, url))
        except Exception:
            return True
    return False


def _use_live_bsk(web_mod: Any) -> Any:
    """Return the live BSK driver only for the real BrowserSession, never patched test sessions."""
    if type(web_mod.SESSION) is not web_mod.BrowserSession:
        return None
    from hark.tools.bsk_driver import BSK_DRIVER
    return BSK_DRIVER if BSK_DRIVER.available() else None


def _serialize_browser_provider(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Keep provider selection and the corresponding browser action in one critical section."""
    @wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with _BROWSER_PROVIDER_LOCK:
            return fn(*args, **kwargs)
    return wrapped


def _resolve_browser_provider(
    web_mod: Any,
    action: str,
    *,
    use_live_bsk_fn: Optional[Callable[[Any], Any]] = None,
) -> tuple[Any, Optional[dict[str, str]], bool]:
    """Pin one backend to the shared BrowserSession; never migrate refs across providers."""
    live_fn = use_live_bsk_fn if callable(use_live_bsk_fn) else _use_live_bsk
    session = web_mod.SESSION
    if type(session) is not web_mod.BrowserSession:
        return live_fn(web_mod), None, False

    with _BROWSER_PROVIDER_LOCK:
        pinned = getattr(session, _BROWSER_PROVIDER_ATTR, None)
        if pinned == "playwright":
            if action in _BSK_ONLY_BROWSER_ACTIONS:
                return None, {
                    "error": (
                        f"Browser provider is pinned to Playwright for this session; "
                        f"{action} requires BSK. Close the Playwright session before starting a new BSK session."
                    ),
                    "code": "browser_provider_mismatch",
                }, False
            return None, None, False

        live_bsk = live_fn(web_mod)
        if pinned == "bsk":
            if live_bsk is not None:
                return live_bsk, None, False
            if action == "open":
                from hark.tools.bsk_driver import BSK_DRIVER
                BSK_DRIVER.invalidate_local_context()
                setattr(session, _BROWSER_PROVIDER_ATTR, "playwright")
                return None, None, True
            return None, {
                "error": (
                    "Browser provider is pinned to BSK, but the live bridge is unavailable. "
                    "No Playwright fallback was attempted; use browser.open explicitly to start a new session."
                ),
                "code": "browser_provider_unavailable",
            }, False

        if action in _BSK_ONLY_BROWSER_ACTIONS and live_bsk is None:
            return None, {
                "error": f"{action} requires the live BSK browser bridge; no browser provider has been selected.",
                "code": "browser_provider_unavailable",
            }, False

        provider = "bsk" if live_bsk is not None else "playwright"
        setattr(session, _BROWSER_PROVIDER_ATTR, provider)
        return live_bsk, None, False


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


@_serialize_browser_provider
def v3_browser(
    args: dict[str, Any],
    _context: Optional[dict[str, Any]] = None,
    *,
    emit_progress_fn: Optional[Callable[..., None]] = None,
    use_live_bsk_fn: Optional[Callable[[Any], Any]] = None,
) -> dict[str, Any]:
    """Browser actions stay on one provider for the lifetime of the active browser session."""
    from hark.tools import browser as web
    from hark.tools.bsk_driver import normalize_http_url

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
        with _BROWSER_PROVIDER_LOCK:
            pinned = getattr(web.SESSION, _BROWSER_PROVIDER_ATTR, None)
            if pinned == "bsk":
                return {
                    "error": "The live BSK provider does not expose a close operation; the active provider pin was retained.",
                    "code": "browser_provider_close_unsupported",
                }
            try:
                result = web.SESSION.close()
            except Exception as exc:
                return {"error": f"browser close failed: {type(exc).__name__}: {exc}"}
            if hasattr(web.SESSION, _BROWSER_PROVIDER_ATTR):
                delattr(web.SESSION, _BROWSER_PROVIDER_ATTR)
            return result

    bsk, provider_error, provider_reset = _resolve_browser_provider(
        web, action, use_live_bsk_fn=use_live_bsk_fn,
    )
    if provider_error:
        return provider_error

    try:
        if action == "tabs":
            if bsk is None:
                return {"error": "Requires live browser bridge (bsk) to list live browser tabs."}
            res = bsk.tabs()
        elif action == "switch_tab":
            if bsk is None:
                return {"error": "Requires live browser bridge (bsk) to switch live browser tabs."}
            res = bsk.switch_tab(str(args.get("tab") or args.get("url") or args.get("query") or ""))
        elif action == "media_tab":
            if bsk is None:
                return {"error": "Requires live browser bridge (bsk) for same-tab media control."}
            res = bsk.media_tab(
                str(args.get("media_action") or "status"),
                query=str(args.get("query") or ""),
                seek=str(args.get("seek") or ""),
                index=args.get("index"),
                site=str(args.get("site") or "auto"),
            )
        elif action == "open":
            res = bsk.open(normalized_open_url) if bsk is not None else web.SESSION.open(normalized_open_url)
        elif action == "read":
            lim = int(args.get("limit") or 4000)
            res = bsk.read(lim) if bsk is not None else web.SESSION.read(lim)
        elif action == "scroll":
            d = str(args.get("direction") or "down")
            amt = int(args.get("amount") or 600)
            res = bsk.scroll(d, amt) if bsk is not None else web.SESSION.scroll(d, amt)
        elif action == "snapshot":
            lim = int(args.get("limit") or 60)
            res = bsk.snapshot(lim) if bsk is not None else web.SESSION.snapshot(lim)
        elif action == "click":
            if args.get("ref") is None:
                return {"error": "ref is required: the number the last snapshot returned."}
            try:
                ref_int = int(args["ref"])
            except (TypeError, ValueError):
                return {"error": "ref must be the integer ref number from the latest snapshot."}
            res = bsk.click(ref_int) if bsk is not None else web.SESSION.click(ref_int)
        elif action == "fill":
            if args.get("ref") is None:
                return {"error": "ref is required: the number the last snapshot returned."}
            try:
                ref_int = int(args["ref"])
            except (TypeError, ValueError):
                return {"error": "ref must be the integer ref number from the latest snapshot."}
            res = bsk.fill(ref_int, str(args.get("text") or "")) if bsk is not None else web.SESSION.fill(ref_int, str(args.get("text") or ""))
        else:
            return {"error": "browser action must be open, read, scroll, tabs, switch_tab, snapshot, click, fill, media_tab, or close."}
    except Exception as exc:
        if isinstance(exc, (web.BrowserActionRejected, web.BrowserActionOutcomeUnknown)):
            result = exc.as_result()
            result["error"] = f"browser {action} failed: {type(exc).__name__}: {exc}"
            return result
        return {"error": f"browser {action} failed: {type(exc).__name__}: {exc}"}
    if provider_reset:
        res["provider_reset"] = {
            "from": "bsk",
            "to": "playwright",
            "reason": "explicit_open_after_bsk_unavailable",
        }
    emit("browser", f"browser.{action}", "done", pct=100, status="error" if "error" in res else "done")
    return res
