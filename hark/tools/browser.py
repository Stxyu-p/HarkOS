"""One persistent Chromium session, so the voice can read and act on a page.

Refs are stable for one snapshot: they index the interactive elements that snapshot
returned. Re-snapshot after anything changes the page.
"""

from __future__ import annotations

from functools import wraps
import json
import re
import threading
import urllib.parse
from typing import Any, Optional

from .browser_contract import (
    action_completed_result, action_rejected_result, action_unknown_result,
)

_ELEMENTS = "a, button, input, select, textarea, [role=button], [role=link], [role=tab], [role=menuitem], [role=option], [role=combobox], [contenteditable=true]"
_MAX_ELEMENTS = 80

_DOMAIN_LIKE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)+(?:[:/?#].*)?$")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")


def normalize_http_url(raw: str) -> tuple[Optional[str], Optional[str]]:
    """Auto-prepend https:// to bare domains; strictly reject dangerous non-http(s) schemes."""
    text = str(raw or "").strip()
    if not text:
        return None, "open needs an http(s) url."
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        return None, "open needs an http(s) url."
    m = _SCHEME_RE.match(text)
    if m:
        scheme = m.group(1).lower()
        if scheme in ("http", "https"):
            parsed = urllib.parse.urlparse(text)
            if not parsed.netloc:
                return None, "open needs an http(s) url."
            return text, None
        return None, f"open needs an http(s) url (scheme '{scheme}:' is not allowed)."
    if _DOMAIN_LIKE_RE.match(text) and " " not in text:
        return f"https://{text}", None
    return None, "open needs an http(s) url."


_MEDIA_SELECTOR_DEFAULTS = {
    "list_tracks": 'a#video-title, ytd-compact-video-renderer a#thumbnail, [data-testid="tracklist-row"]',
    "pick_track": 'a#video-title, ytd-compact-video-renderer a#video-title, [data-testid="tracklist-row"] button',
    "next_button": '.ytp-next-button, [data-testid="control-button-skip-forward"]',
    "prev_button": '.ytp-prev-button, [data-testid="control-button-skip-back"]',
}
_MEDIA_DOMAINS = {
    "youtube": ("youtube.com", "youtu.be"),
    "spotify": ("open.spotify.com",),
    "auto": ("youtube.com", "youtu.be", "open.spotify.com"),
}
_MEDIA_ACTIONS: frozenset[str] = frozenset({
    "play", "pause", "toggle", "seek", "next", "previous", "status",
    "list_tracks", "pick_track", "search_in_tab", "mute", "unmute",
    "volume_up", "volume_down",
})
VALID_BROWSER_ACTIONS: frozenset[str] = frozenset({
    "open", "read", "scroll", "tabs", "switch_tab", "snapshot", "click", "fill",
    "press", "select", "back", "forward", "reload", "new_tab", "close_tab", "media_tab", "close",
})


def _parse_seek_delta(seek: str) -> tuple[str, float]:
    """Parse '+30', '-15', '120', or '2:15' into ('delta'|'abs', seconds)."""
    s = str(seek or "").strip().lower().rstrip("s")
    if not s:
        return "delta", 0.0
    if s[0] in ("+", "-"):
        try:
            return "delta", float(s)
        except ValueError as exc:
            raise ValueError("seek must be a time such as '+30', '-15', '120', or '2:15'.") from exc
    if ":" in s:
        parts = s.split(":")
        try:
            nums = [float(p) for p in parts]
        except ValueError as exc:
            raise ValueError("seek must be a time such as '+30', '-15', '120', or '2:15'.") from exc
        if len(nums) == 2:
            return "abs", nums[0] * 60.0 + nums[1]
        if len(nums) == 3:
            return "abs", nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]
        raise ValueError("seek must be a time such as '+30', '-15', '120', or '2:15'.")
    try:
        return "abs", float(s)
    except ValueError as exc:
        raise ValueError("seek must be a time such as '+30', '-15', '120', or '2:15'.") from exc


def _host_matches(url: str, domains: tuple[str, ...]) -> bool:
    """Return True when the URL host equals or is a subdomain of a known media domain."""
    host = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in domains)


class BrowserActionRejected(RuntimeError):
    """A browser action was rejected before any input could be dispatched."""

    def __init__(self, action: str, detail: str, target: Any = None) -> None:
        self.action = action
        self.detail = str(detail)
        self.target = target
        super().__init__(self.detail)

    def as_result(self) -> dict[str, Any]:
        return action_rejected_result(
            self.action, self.detail, driver="playwright", target=self.target,
            verification_level="validation_rejected",
        )


class BrowserActionOutcomeUnknown(RuntimeError):
    """An invoked UI action failed with dispatch/effect status that cannot be established."""

    def __init__(self, action: str, detail: str, target: Any = None) -> None:
        self.action = action
        self.detail = str(detail)
        self.target = target
        super().__init__(f"{action} outcome unknown: {detail}")

    def as_result(self) -> dict[str, Any]:
        return action_unknown_result(
            self.action, self.detail, driver="playwright", target=self.target,
        )


def _serialized(method):
    """Keep Playwright's sync page and snapshot refs safe across concurrent requests."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._operation_lock:
            return method(self, *args, **kwargs)
    return wrapped


class BrowserSession:
    """Lazy Playwright Chromium that survives between tool calls and is closed on demand."""

    def __init__(self, headless: bool = True, profile_dir: Optional[str] = None) -> None:
        self.headless = bool(headless)
        self.profile_dir = profile_dir
        self._operation_lock = threading.RLock()
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self.page: Any = None
        self._snapshot_handles: dict[int, Any] = {}
        self._snapshot_labels: dict[int, str] = {}
        self._snapshot_url: Optional[str] = None
        self._tab_ids: dict[int, str] = {}
        self._tab_seq: int = 0

    def _tab_id_for(self, page: Any) -> str:
        """Assign and return a stable pw-N id for a Playwright page."""
        key = id(page)
        tid = self._tab_ids.get(key)
        if tid is None:
            self._tab_seq += 1
            tid = f"pw-{self._tab_seq}"
            self._tab_ids[key] = tid
        return tid

    def _pages(self) -> list[Any]:
        """All open pages in the context, including the active one."""
        if self._context is not None:
            try:
                pages = list(self._context.pages or [])
            except Exception:
                pages = []
            if pages:
                return pages
        if self.page is not None:
            return [self.page]
        return []

    @property
    def active_tab_url(self) -> str:
        with self._operation_lock:
            return str(getattr(self.page, "url", "") or "") if self.page is not None else ""

    def _ensure(self) -> Any:
        if self.page is not None:
            return self.page
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("playwright is not installed (pip install playwright, then python -m playwright install chromium)") from exc

        self._pw = sync_playwright().start()
        launch: dict[str, Any] = {"headless": self.headless}
        profile_dir = self.profile_dir
        if profile_dir is None:
            from hark.core.paths import resolve_user_paths
            profile_dir = str(resolve_user_paths().root / "browser-profile")
        if profile_dir:
            self._context = self._pw.chromium.launch_persistent_context(profile_dir, **launch)
            self.page = self._context.pages[0] if self._context.pages else self._context.new_page()
        else:
            self._browser = self._pw.chromium.launch(**launch)
            self._context = self._browser.new_context()
            self.page = self._context.new_page()
        return self.page

    def _clear_snapshot(self) -> None:
        self._snapshot_handles.clear()
        self._snapshot_labels.clear()
        self._snapshot_url = None

    def _consumed(self, result: dict[str, Any]) -> dict[str, Any]:
        """Tell the caller refs are dead and a fresh snapshot is required.

        Every mutating page action discards the snapshot (so an ambiguous
        timeout cannot replay it), but the result said nothing — callers
        learned only via a second failed call. Mutating results now carry
        ``snapshot_consumed: True`` so the loop is snapshot → action →
        snapshot without a wasted round-trip.
        """
        result["snapshot_consumed"] = True
        return result

    def label_for_ref(self, ref: Any) -> str:
        """Return the label captured for a ref in the most recent snapshot."""
        with self._operation_lock:
            try:
                return self._snapshot_labels.get(int(ref), "")
            except (TypeError, ValueError):
                return ""

    def _handle_for_ref(self, ref: Any) -> tuple[Any, int]:
        try:
            index = int(ref)
        except (TypeError, ValueError) as exc:
            raise ValueError("ref must be an integer from the latest snapshot.") from exc
        page = self._ensure()
        if self._snapshot_url is None or self._snapshot_url != page.url:
            self._clear_snapshot()
            raise RuntimeError("Snapshot is stale; take a new snapshot before acting.")
        handle = self._snapshot_handles.get(index)
        if handle is None:
            raise ValueError("Unknown or stale ref; take a new snapshot and use one of its refs.")
        return handle, index

    @_serialized
    def open(self, url: str, timeout_ms: int = 20000) -> dict[str, Any]:
        page = self._ensure()
        self._clear_snapshot()
        page.goto(str(url), wait_until="domcontentloaded", timeout=timeout_ms)
        return {"status": "opened", "url": page.url, "title": page.title()}

    @_serialized
    def read(self, limit: int = 4000) -> dict[str, Any]:
        page = self._ensure()
        raw = str(page.evaluate("() => (document.body && document.body.innerText) || ''") or "").strip()
        cap = max(200, min(int(limit or 4000), 16000))
        clipped = raw[:cap] + (" …[truncated]" if len(raw) > cap else "")
        return {"status": "ok", "url": page.url, "title": page.title(), "text": clipped, "chars": len(raw)}

    @_serialized
    def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        page = self._ensure()
        d = str(direction or "down").strip().lower()
        if d == "top":
            page.evaluate("() => window.scrollTo(0, 0)")
        elif d == "bottom":
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        else:
            dy = -abs(int(amount or 600)) if d == "up" else abs(int(amount or 600))
            page.evaluate(f"(dy) => window.scrollBy(0, dy)", dy)
        return {"status": "scrolled", "direction": d, "url": page.url}

    @_serialized
    def snapshot(self, limit: int = _MAX_ELEMENTS) -> dict[str, Any]:
        page = self._ensure()
        self._clear_snapshot()
        if str(getattr(page, "url", "") or "") in ("", "about:blank"):
            # Round 4: snapshot on a blank page used to return count=0 with
            # no signal — indistinguishable from "empty page". Say it.
            return {"status": "snapshot", "url": page.url, "title": page.title(),
                    "count": 0, "elements": [], "note": "no page is open (about:blank); run browser action='open' with a URL first"}
        nodes = page.locator(_ELEMENTS)
        count = min(int(nodes.count()), max(1, min(int(limit), _MAX_ELEMENTS)))
        rows: list[dict[str, Any]] = []
        for i in range(count):
            node = nodes.nth(i)
            try:
                # Visibility gate (round 6): hidden options/menus exist in
                # the DOM, so a closed custom dropdown used to advertise
                # refs the user cannot see or click. Skip invisible nodes;
                # refs are the index into visible rows, not DOM order.
                try:
                    if not node.is_visible():
                        continue
                except Exception:
                    pass
                name = (node.get_attribute("aria-label") or node.inner_text(timeout=500) or "").strip()
                if not name:
                    name = (node.get_attribute("placeholder") or node.get_attribute("name") or "").strip()
                handle = node.element_handle(timeout=500)
                if handle is None:
                    continue
                label = name[:120]
                ref = len(rows)
                self._snapshot_handles[ref] = handle
                self._snapshot_labels[ref] = label
                rows.append({"ref": ref, "tag": node.evaluate("n => n.tagName.toLowerCase()"), "name": label})
            except Exception:
                continue
        self._snapshot_url = page.url
        return {"status": "snapshot", "url": page.url, "title": page.title(), "count": len(rows), "elements": rows}

    @_serialized
    def click(self, ref: int, timeout_ms: int = 8000) -> dict[str, Any]:
        try:
            page = self._ensure()
            handle, index = self._handle_for_ref(ref)
            before_url, before_title = page.url, page.title()
        except Exception as exc:
            raise BrowserActionRejected("click", str(exc), target=ref) from exc
        # Consume the snapshot before dispatch: a timeout may happen after the click landed.
        self._clear_snapshot()
        try:
            handle.click(timeout=timeout_ms)
            page.wait_for_timeout(150)
            try:
                target_visible = bool(handle.is_visible())
            except Exception:
                target_visible = False
            after_url, after_title = page.url, page.title()
        except Exception as exc:
            self._clear_snapshot()
            raise BrowserActionOutcomeUnknown("click", str(exc), target=index) from exc
        self._clear_snapshot()
        url_changed, title_changed = after_url != before_url, after_title != before_title
        result = action_completed_result(
            "click", index, driver="playwright", reported_ok=True,
            effect_confirmed=False,
            verification={
                "dispatched": True,
                "url_changed": url_changed,
                "title_changed": title_changed,
                "target_visible": target_visible,
                "observable_change": url_changed or title_changed or not target_visible,
            },
        )
        result["url"] = after_url
        return self._consumed(result)

    @_serialized
    def fill(self, ref: int, text: str, timeout_ms: int = 8000) -> dict[str, Any]:
        try:
            self._ensure()
            handle, index = self._handle_for_ref(ref)
        except Exception as exc:
            raise BrowserActionRejected("fill", str(exc), target=ref) from exc
        # Pre-dispatch capability check (round 4): a <select> can never be
        # filled, and readonly/disabled/password controls stall Playwright
        # for the full timeout before dying as "outcome unknown". Reject
        # those BEFORE consuming the snapshot so the caller can adapt
        # (e.g. click a select/radio/checkbox ref instead) without a
        # burned snapshot or an 8-second hang.
        try:
            kind = str(handle.evaluate(
                "el => el.tagName.toLowerCase() + '|' + (el.type||'') + '|' + (el.readOnly?'ro':'') + '|' + (el.disabled?'dis':'') + '|' + (el.isContentEditable?'ce':'')"
            ) or "")
        except Exception:
            kind = ""
        tag, etype, ro, dis, ce = (kind.split("|") + ["", "", "", "", ""])[:5]
        if tag == "select":
            raise BrowserActionRejected(
                "fill",
                "ref points to a <select>; fill cannot set dropdowns — use browser action='select' with ref and text=<option label or value>.",
                target=index,
            )
        if dis == "dis":
            raise BrowserActionRejected("fill", "ref points to a disabled element; it cannot be filled.", target=index)
        if ro == "ro":
            raise BrowserActionRejected("fill", "ref points to a readonly element; it cannot be filled.", target=index)
        if etype == "password":
            raise BrowserActionRejected(
                "fill",
                "ref points to a password field; browser fill refuses to type secrets. Ask the user to type it, or use press on visible fields only.",
                target=index,
            )
        # Consume the ref before dispatch so an ambiguous timeout cannot replay the action.
        self._clear_snapshot()
        try:
            handle.fill(str(text), timeout=timeout_ms)
        except Exception as exc:
            self._clear_snapshot()
            raise BrowserActionOutcomeUnknown("fill", str(exc), target=index) from exc
        # A contenteditable div has no input_value(): the fill already succeeded, so a failed
        # read-back must not turn it into "unknown" and invite a duplicate.
        value, value_observed = "", False
        try:
            if hasattr(handle, "input_value"):
                value = str(handle.input_value(timeout=2000) or "")
                value_observed = True
        except Exception:
            try:
                value = str(handle.evaluate("el => el.value ?? el.innerText ?? ''") or "")
                value_observed = True
            except Exception:
                value, value_observed = "", False
        self._clear_snapshot()
        value_matches = value_observed and value == str(text)
        return self._consumed(action_completed_result(
            "fill", index, driver="playwright", reported_ok=value_matches,
            effect_confirmed=value_matches,
            verification={"ok": value_matches, "value": value, "value_observed": value_observed},
        ))

    @_serialized
    def back(self, timeout_ms: int = 20000) -> dict[str, Any]:
        page = self._ensure()
        self._clear_snapshot()
        result = page.go_back(wait_until="domcontentloaded", timeout=timeout_ms)
        return self._consumed({"status": "back", "url": page.url, "navigated": result is not None})

    @_serialized
    def forward(self, timeout_ms: int = 20000) -> dict[str, Any]:
        page = self._ensure()
        self._clear_snapshot()
        result = page.go_forward(wait_until="domcontentloaded", timeout=timeout_ms)
        return self._consumed({"status": "forward", "url": page.url, "navigated": result is not None})

    @_serialized
    def reload(self, timeout_ms: int = 20000) -> dict[str, Any]:
        page = self._ensure()
        self._clear_snapshot()
        page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
        return self._consumed({"status": "reloaded", "url": page.url, "title": page.title()})

    @_serialized
    def new_tab(self, url: str = "", timeout_ms: int = 20000) -> dict[str, Any]:
        self._ensure()
        if self._context is None:
            return {"error": "browser context is unavailable; retry the open first."}
        page = self._context.new_page()
        self.page = page
        self._clear_snapshot()
        if str(url or "").strip():
            page.goto(str(url), wait_until="domcontentloaded", timeout=timeout_ms)
        return {"status": "opened_tab", "tab_id": self._tab_id_for(page), "url": page.url, "title": page.title()}

    @_serialized
    def close_tab(self, target: str = "") -> dict[str, Any]:
        page = self._ensure()
        pages = self._pages()
        t = str(target or "").strip()
        if not t:
            chosen = page
        else:
            by_id = [p for p in pages if self._tab_id_for(p) == t]
            needle = t.casefold()
            matches = by_id or [
                p for p in pages
                if needle in str(getattr(p, "url", "") or "").casefold()
            ]
            if len(matches) > 1:
                return {"error": "Tab target is ambiguous; use an exact tab id from tabs()."}
            if not matches:
                return {"error": f"No matching tab found for '{t}'. Refresh the tab list and choose an open tab."}
            chosen = matches[0]
        if len(pages) <= 1:
            return {"error": "Cannot close the last tab; use browser action='close' to end the session."}
        closed_id = self._tab_id_for(chosen)
        closed_url = str(getattr(chosen, "url", "") or "")
        was_active = chosen is page
        chosen.close()
        self._tab_ids.pop(id(chosen), None)
        if was_active:
            remaining = [p for p in self._pages() if p is not chosen]
            self.page = remaining[0] if remaining else None
            self._clear_snapshot()
        return {"status": "closed_tab", "tab_id": closed_id, "url": closed_url}

    @_serialized
    def press(self, key: str, ref: Any = None, timeout_ms: int = 8000) -> dict[str, Any]:
        pressed_key = str(key or "").strip()
        if not pressed_key:
            return {"error": "key is required for press, for example 'Enter' or 'Escape'."}
        if ref is None:
            page = self._ensure()
            self._clear_snapshot()
            page.keyboard.press(pressed_key)
            return self._consumed({"status": "pressed", "key": pressed_key, "url": page.url})
        try:
            page = self._ensure()
            handle, index = self._handle_for_ref(ref)
            before_url, before_title = page.url, page.title()
        except Exception as exc:
            raise BrowserActionRejected("press", str(exc), target=ref) from exc
        self._clear_snapshot()
        try:
            handle.press(pressed_key, timeout=timeout_ms)
            page.wait_for_timeout(150)
            after_url, after_title = page.url, page.title()
        except Exception as exc:
            self._clear_snapshot()
            raise BrowserActionOutcomeUnknown("press", str(exc), target=index) from exc
        self._clear_snapshot()
        result = action_completed_result(
            "press", index, driver="playwright", reported_ok=True,
            effect_confirmed=False,
            verification={
                "dispatched": True,
                "key": pressed_key,
                "url_changed": after_url != before_url,
                "title_changed": after_title != before_title,
            },
        )
        result["url"] = after_url
        return self._consumed(result)

    @_serialized
    def select(self, ref: int, text: str, timeout_ms: int = 8000) -> dict[str, Any]:
        """Choose one native <select> option by value or visible label."""
        wanted = str(text or "").strip()
        if not wanted:
            raise BrowserActionRejected(
                "select", "text is required: the option label or value shown in the snapshot.", target=ref
            )
        try:
            page = self._ensure()
            handle, index = self._handle_for_ref(ref)
        except Exception as exc:
            raise BrowserActionRejected("select", str(exc), target=ref) from exc
        try:
            raw_options = handle.evaluate(
                "el => Array.from(el.options || []).map(o => ({value: String(o.value ?? ''), label: String(o.label ?? o.text ?? '').trim(), disabled: !!o.disabled}))"
            ) or []
        except Exception:
            raw_options = []
        options = [
            {"value": str(o.get("value") or ""), "label": str(o.get("label") or ""), "disabled": bool(o.get("disabled"))}
            for o in raw_options
            if isinstance(o, dict)
        ]
        if not options:
            raise BrowserActionRejected(
                "select",
                "ref does not point to a native <select> with options. Use fill for text inputs or click for checkboxes, radios, and custom dropdowns.",
                target=index,
            )
        exact_value = [o for o in options if o["value"] == wanted]
        exact_label = [o for o in options if o["label"] == wanted]
        folded_label = [o for o in options if str(o["label"]).casefold() == wanted.casefold()]
        matches = exact_value or exact_label or folded_label
        available = ", ".join(f"{o['label']}={o['value']}" for o in options[:20])
        if not matches:
            raise BrowserActionRejected(
                "select", f"no option matching '{wanted}'. Available: {available}.", target=index
            )
        if len({o["value"] for o in matches}) > 1:
            raise BrowserActionRejected(
                "select",
                f"option '{wanted}' is ambiguous (more than one value matches). Available: {available}. "
                "Use an exact option value.",
                target=index,
            )
        chosen = matches[0]
        if chosen["disabled"]:
            raise BrowserActionRejected(
                "select", f"option '{chosen['label']}' is disabled and cannot be selected.", target=index
            )
        # The browser may change value itself after dispatch; only a clean
        # pre-dispatch failure can safely vanish without an outcome-unknown.
        self._clear_snapshot()
        try:
            handle.select_option(value=chosen["value"], timeout=timeout_ms)
        except Exception as exc:
            self._clear_snapshot()
            raise BrowserActionOutcomeUnknown("select", str(exc), target=index) from exc
        try:
            observed = str(handle.input_value(timeout=2000) or "")
        except Exception:
            try:
                observed = str(handle.evaluate("el => String(el.value ?? '')") or "")
            except Exception:
                observed = ""
        confirmed = observed == chosen["value"]
        self._clear_snapshot()
        result = action_completed_result(
            "select", index, driver="playwright", reported_ok=confirmed,
            effect_confirmed=confirmed,
            verification={
                "ok": confirmed,
                "value": observed,
                "label": chosen["label"],
                "requested": wanted,
                "value_observed": bool(observed or confirmed),
            },
        )
        return self._consumed(result)

    def _load_media_selectors(self, site: str) -> dict[str, str]:
        """Return media selectors for a site, merging validated Forge adapter overrides over defaults."""
        defaults = dict(_MEDIA_SELECTOR_DEFAULTS)
        try:
            from hark.forge.store import FORGE_STORE, validate_css_selector
        except Exception:
            return defaults
        raw: Optional[dict[str, Any]] = None
        try:
            loader = getattr(self, "_adapter_loader", None)
            if callable(loader):
                raw = loader(site)
            else:
                item = FORGE_STORE.get_adapter(site)
                raw = item.get("spec") if isinstance(item, dict) else None
        except Exception:
            raw = None
        if not isinstance(raw, dict):
            return defaults
        sels = raw.get("selectors") if isinstance(raw.get("selectors"), dict) else {}
        merged = dict(defaults)
        for key in defaults:
            val = sels.get(key)
            if isinstance(val, str):
                ok, _ = validate_css_selector(val)
                if ok:
                    merged[key] = val.strip()
        return merged

    def _find_media_page(self, site: str = "auto") -> Any:
        """First page whose host matches the requested media site (auto: audible fallback)."""
        want = str(site or "auto").strip().lower()
        allowed = _MEDIA_DOMAINS.get(want)
        if allowed is None:
            return None
        pages = self._pages()
        for page in pages:
            if _host_matches(str(getattr(page, "url", "") or ""), allowed):
                return page
        if want == "auto":
            for page in pages:
                try:
                    audible = page.evaluate(
                        "() => !!(document.querySelector('video, audio') && !document.querySelector('video, audio').paused)"
                    )
                except Exception:
                    audible = False
                if audible:
                    return page
        return None

    @_serialized
    def tabs(self) -> dict[str, Any]:
        """List this session's pages with stable ids and the active flag."""
        page = self._ensure()
        rows: list[dict[str, Any]] = []
        for p in self._pages():
            try:
                title = p.title()
            except Exception:
                title = ""
            rows.append({
                "id": self._tab_id_for(p),
                "url": str(getattr(p, "url", "") or ""),
                "title": str(title or ""),
                "active": p is page,
            })
        return {"status": "ok", "driver": "playwright", "tabs": rows, "count": len(rows)}

    @_serialized
    def switch_tab(self, target: str) -> dict[str, Any]:
        """Make the page matching an id or a title/URL keyword the active page."""
        t = str(target or "").strip()
        if not t:
            return {"error": "tab id or title/domain keyword is required."}
        page = self._ensure()
        listed = self.tabs()
        rows = [row for row in (listed.get("tabs") or []) if isinstance(row, dict)]
        pages = self._pages()
        by_id = {str(row.get("id") or ""): p for row, p in zip(rows, pages)}
        exact = [row for row in rows if str(row.get("id") or "") == t]
        if exact:
            matched = exact[0]
        else:
            needle = t.casefold()
            matches = [
                row for row in rows
                if needle in str(row.get("title") or "").casefold()
                or needle in str(row.get("url") or "").casefold()
            ]
            if len(matches) > 1:
                options = [
                    {"id": str(row.get("id") or ""), "title": str(row.get("title") or ""), "url": str(row.get("url") or "")}
                    for row in matches
                ]
                return {"error": "Tab target is ambiguous; use an exact tab id.", "matches": options}
            matched = matches[0] if matches else None
        if matched is None:
            return {"error": f"No matching tab found for '{t}'. Refresh the tab list and choose an open tab."}
        chosen = by_id.get(str(matched.get("id") or ""))
        if chosen is None:
            return {"error": f"No matching tab found for '{t}'. Refresh the tab list and choose an open tab."}
        self.page = chosen
        self._clear_snapshot()
        return {
            "status": "switched", "driver": "playwright",
            "tab_id": str(matched.get("id") or ""),
            "url": str(matched.get("url") or ""), "title": str(matched.get("title") or ""),
        }

    @_serialized
    def media_tab(
        self,
        media_action: str,
        *,
        query: str = "",
        seek: str = "",
        index: Optional[int] = None,
        site: str = "auto",
    ) -> dict[str, Any]:
        """Control YouTube/Spotify/HTML5 media in one of this session's own pages."""
        act = str(media_action or "status").strip().lower()
        if act not in _MEDIA_ACTIONS:
            return {
                "error": f"media_action must be one of: {', '.join(sorted(_MEDIA_ACTIONS))}.",
                "code": "invalid_arg",
            }
        site = str(site or "auto").strip().lower()
        if index is not None:
            if isinstance(index, bool) or not isinstance(index, (int, float, str)):
                return {"error": "index must be a whole number, for example 1.", "code": "invalid_arg"}
            try:
                index_value = int(str(index).strip()) if isinstance(index, str) else int(index)
            except (TypeError, ValueError):
                return {"error": "index must be a whole number, for example 1.", "code": "invalid_arg"}
            if isinstance(index, float) and not index.is_integer():
                return {"error": "index must be a whole number, for example 1.", "code": "invalid_arg"}
            index = index_value
        try:
            mode, sec = _parse_seek_delta(seek)
        except ValueError as exc:
            return {"error": str(exc), "code": "invalid_arg"}
        page = self._find_media_page(site=site)
        if page is None:
            if act == "search_in_tab" and str(query or "").strip():
                target_url = (
                    f"https://open.spotify.com/search/{urllib.parse.quote(query)}"
                    if site == "spotify"
                    else f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
                )
                active = self._ensure()
                self._clear_snapshot()
                active.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                return {
                    "ok": True, "status": "navigated", "driver": "playwright",
                    "same_tab": False, "url": target_url, "tab_id": self._tab_id_for(active),
                }
            return {"error": f"No open {site} media tab found. Use media_action='search_in_tab' with a query to open one."}

        self.page = page
        self._clear_snapshot()
        tab_url = str(getattr(page, "url", "") or "")
        if act == "search_in_tab":
            if not str(query or "").strip():
                return {"error": "query is required for search_in_tab."}
            is_spotify = (site == "spotify") or ("spotify.com" in tab_url.lower())
            target_url = (
                f"https://open.spotify.com/search/{urllib.parse.quote(query)}"
                if is_spotify
                else f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
            )
            page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            return {
                "ok": True, "status": "navigated", "driver": "playwright",
                "same_tab": True, "url": target_url, "tab_id": self._tab_id_for(page),
            }

        resolved_site = "spotify" if (site == "spotify" or "spotify.com" in tab_url.lower()) else "youtube"
        selectors = self._load_media_selectors(resolved_site)
        payload = {
            "action": act,
            "mode": mode,
            "seconds": sec,
            "index": int(index) if index is not None else 1,
            "query": str(query or ""),
            "selectors": selectors,
        }
        js = (
            f"(() => {{ const p = {json.dumps(payload, ensure_ascii=False)}; "
            "const sel = p.selectors || {}; "
            "const v = document.querySelector('video, audio'); "
            "if (p.action === 'list_tracks') { "
            "  const els = Array.from(document.querySelectorAll(sel.list_tracks || 'a#video-title')); "
            "  const items = els.slice(0, 12).map((el, i) => ({index: i+1, title: (el.getAttribute('title') || el.innerText || '').trim().slice(0, 100)})).filter(x => x.title); "
            "  return {ok: true, tracks: items, title: document.title}; "
            "} "
            "if (p.action === 'pick_track') { "
            "  const els = Array.from(document.querySelectorAll(sel.pick_track || 'a#video-title')); "
            "  let target = null; "
            "  if (p.query) { const q = p.query.toLowerCase(); target = els.find(el => ((el.getAttribute('title')||el.innerText||'').toLowerCase()).includes(q)); } "
            "  if (!target) target = els[Math.max(0, (p.index || 1) - 1)]; "
            "  if (!target) return {ok: false, error: 'No matching track in tab.'}; "
            "  target.click(); return {ok: true, picked: (target.getAttribute('title') || target.innerText || '').trim().slice(0, 100)}; "
            "} "
            "if (p.action === 'next') { const b = document.querySelector(sel.next_button || '.ytp-next-button'); if (!b) return {ok: false, error: 'No next button found in tab.'}; b.click(); return {ok: true, action: 'next'}; } "
            "if (p.action === 'previous') { const b = document.querySelector(sel.prev_button || '.ytp-prev-button'); if (!b) return {ok: false, error: 'No previous button found in tab.'}; b.click(); return {ok: true, action: 'previous'}; } "
            "if (!v) return {ok: false, error: 'No video/audio element found in tab.', title: document.title}; "
            "if (p.action === 'play') v.play(); "
            "else if (p.action === 'pause') v.pause(); "
            "else if (p.action === 'toggle') { if (v.paused) v.play(); else v.pause(); } "
            "else if (p.action === 'seek') { const nextT = p.mode === 'delta' ? (v.currentTime + p.seconds) : p.seconds; v.currentTime = Math.max(0, Math.min(v.duration || nextT, nextT)); } "
            "else if (p.action === 'mute') v.muted = true; "
            "else if (p.action === 'unmute') v.muted = false; "
            "else if (p.action === 'volume_down') { v.muted = false; v.volume = Math.max(0, Math.min(1, (v.volume || 0) - 0.1)); } "
            "else if (p.action === 'volume_up') { v.muted = false; v.volume = Math.max(0, Math.min(1, (v.volume || 0) + 0.1)); } "
            "return {ok: true, title: document.title, paused: v.paused, muted: !!v.muted, volume: Math.round((v.volume || 0) * 100) / 100, currentTime: Math.round(v.currentTime || 0), duration: Math.round(v.duration || 0)}; "
            "})()"
        )
        # Pages like YouTube search render results asynchronously after navigation;
        # wait briefly for the relevant DOM so list/pick/status don't race the render.
        if hasattr(page, "wait_for_selector"):
            wait_sel = None
            if act in ("list_tracks", "pick_track"):
                wait_sel = selectors.get("list_tracks") or selectors.get("pick_track")
            elif act in ("play", "pause", "toggle", "seek", "status", "mute", "unmute", "volume_up", "volume_down"):
                wait_sel = "video, audio"
            if wait_sel:
                try:
                    page.wait_for_selector(wait_sel, timeout=5000)
                except Exception:
                    pass
        pre_media_level: Optional[dict[str, Any]] = None
        if act in ("next", "previous", "pick_track"):
            try:
                pre_media_level = page.evaluate(
                    "(() => { const v = document.querySelector('video, audio'); "
                    "return v ? {volume: v.volume, muted: !!v.muted} : null; })()"
                )
            except Exception:
                pre_media_level = None
            if not isinstance(pre_media_level, dict):
                pre_media_level = getattr(self, "_last_media_level", None)
        try:
            data = page.evaluate(js)
        except Exception as exc:
            return {"error": f"playwright media action failed: {type(exc).__name__}: {exc}", "driver": "playwright"}
        self._clear_snapshot()
        if not isinstance(data, dict):
            return {"error": "playwright media action returned no structured result.", "driver": "playwright", "raw": str(data)[:400]}
        if isinstance(data.get("volume"), (int, float)):
            self._last_media_level = {"volume": data["volume"], "muted": bool(data.get("muted"))}
        if act in ("next", "previous", "pick_track") and data.get("ok") and isinstance(pre_media_level, dict):
            restored = False
            for _attempt in range(20):
                try:
                    level = page.evaluate(
                        "(() => { const v = document.querySelector('video, audio'); "
                        "return v ? {volume: v.volume, muted: !!v.muted} : null; })()"
                    )
                except Exception:
                    level = None
                if isinstance(level, dict):
                    try:
                        page.evaluate(
                            "((args) => { const v = document.querySelector('video, audio'); "
                            "if (v) { v.volume = Math.max(0, Math.min(1, Number(args.volume))); v.muted = !!args.muted; } })("
                            + json.dumps(pre_media_level) + ")"
                        )
                        restored = True
                    except Exception:
                        pass
                    break
                try:
                    page.wait_for_timeout(250)
                except Exception:
                    break
            if restored:
                data = {**data, "volume_preserved": pre_media_level.get("volume"), "muted_preserved": bool(pre_media_level.get("muted"))}
                self._last_media_level = dict(pre_media_level)
        return {"driver": "playwright", **data}

    @_serialized
    def close(self) -> dict[str, Any]:
        for obj in (self._context, self._browser):
            try:
                obj.close() if obj is not None else None
            except Exception:
                pass
        try:
            self._pw.stop() if self._pw is not None else None
        except Exception:
            pass
        self._pw = self._browser = self._context = self.page = None
        self._tab_ids.clear()
        self._tab_seq = 0
        self._clear_snapshot()
        return {"status": "closed"}

    @property
    def is_open(self) -> bool:
        with self._operation_lock:
            return self.page is not None


SESSION = BrowserSession(profile_dir=None)
