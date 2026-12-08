"""One persistent Chromium session, so the voice can read and act on a page.

Refs are stable for one snapshot: they index the interactive elements that snapshot
returned. Re-snapshot after anything changes the page.
"""

from __future__ import annotations

from functools import wraps
import threading
from typing import Any, Optional

from .browser_contract import (
    action_completed_result, action_rejected_result, action_unknown_result,
)

_ELEMENTS = "a, button, input, select, textarea, [role=button], [role=link], [role=tab], [role=menuitem], [contenteditable=true]"
_MAX_ELEMENTS = 80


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
        # Snapshot refs bind to the actual DOM nodes observed, not a moving nth() index.
        self._snapshot_handles: dict[int, Any] = {}
        self._snapshot_labels: dict[int, str] = {}
        self._snapshot_url: Optional[str] = None

    def _ensure(self) -> Any:
        if self.page is not None:
            return self.page
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("playwright is not installed (pip install playwright, then python -m playwright install chromium)") from exc

        self._pw = sync_playwright().start()
        launch: dict[str, Any] = {"headless": self.headless}
        if self.profile_dir:
            self._context = self._pw.chromium.launch_persistent_context(self.profile_dir, **launch)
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
        nodes = page.locator(_ELEMENTS)
        count = min(int(nodes.count()), max(1, min(int(limit), _MAX_ELEMENTS)))
        rows: list[dict[str, Any]] = []
        for i in range(count):
            node = nodes.nth(i)
            try:
                name = (node.get_attribute("aria-label") or node.inner_text(timeout=500) or "").strip()
                if not name:
                    name = (node.get_attribute("placeholder") or node.get_attribute("name") or "").strip()
                handle = node.element_handle(timeout=500)
                if handle is None:
                    continue
                label = name[:120]
                self._snapshot_handles[i] = handle
                self._snapshot_labels[i] = label
                rows.append({"ref": i, "tag": node.evaluate("n => n.tagName.toLowerCase()"), "name": label})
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
        return result

    @_serialized
    def fill(self, ref: int, text: str, timeout_ms: int = 8000) -> dict[str, Any]:
        try:
            self._ensure()
            handle, index = self._handle_for_ref(ref)
        except Exception as exc:
            raise BrowserActionRejected("fill", str(exc), target=ref) from exc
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
        return action_completed_result(
            "fill", index, driver="playwright", reported_ok=value_matches,
            effect_confirmed=value_matches,
            verification={"ok": value_matches, "value": value, "value_observed": value_observed},
        )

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
        self._clear_snapshot()
        return {"status": "closed"}

    @property
    def is_open(self) -> bool:
        with self._operation_lock:
            return self.page is not None


SESSION = BrowserSession()
