"""One persistent Chromium session, so the voice can read and act on a page.

Refs are stable for one snapshot: they index the interactive elements that snapshot
returned. Re-snapshot after anything changes the page.
"""

from __future__ import annotations

from typing import Any, Optional

_ELEMENTS = "a, button, input, select, textarea, [role=button], [role=link], [role=tab], [role=menuitem], [contenteditable=true]"
_MAX_ELEMENTS = 80


class BrowserSession:
    """Lazy Playwright Chromium that survives between tool calls and is closed on demand."""

    def __init__(self, headless: bool = True, profile_dir: Optional[str] = None) -> None:
        self.headless = bool(headless)
        self.profile_dir = profile_dir
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self.page: Any = None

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

    def open(self, url: str, timeout_ms: int = 20000) -> dict[str, Any]:
        page = self._ensure()
        page.goto(str(url), wait_until="domcontentloaded", timeout=timeout_ms)
        return {"status": "opened", "url": page.url, "title": page.title()}

    def snapshot(self, limit: int = _MAX_ELEMENTS) -> dict[str, Any]:
        page = self._ensure()
        nodes = page.locator(_ELEMENTS)
        count = min(int(nodes.count()), max(1, min(int(limit), _MAX_ELEMENTS)))
        rows: list[dict[str, Any]] = []
        for i in range(count):
            node = nodes.nth(i)
            try:
                name = (node.get_attribute("aria-label") or node.inner_text(timeout=500) or "").strip()
                if not name:
                    name = (node.get_attribute("placeholder") or node.get_attribute("name") or "").strip()
            except Exception:
                continue
            rows.append({"ref": i, "tag": node.evaluate("n => n.tagName.toLowerCase()"), "name": name[:120]})
        return {"status": "snapshot", "url": page.url, "title": page.title(), "count": len(rows), "elements": rows}

    def click(self, ref: int, timeout_ms: int = 8000) -> dict[str, Any]:
        page = self._ensure()
        before = page.url
        page.locator(_ELEMENTS).nth(int(ref)).click(timeout=timeout_ms)
        page.wait_for_timeout(150)
        return {"status": "clicked", "ref": int(ref), "url": page.url,
                "verification": {"changed": page.url != before, "url": page.url}}

    def fill(self, ref: int, text: str, timeout_ms: int = 8000) -> dict[str, Any]:
        page = self._ensure()
        node = page.locator(_ELEMENTS).nth(int(ref))
        node.fill(str(text), timeout=timeout_ms)
        value = node.input_value(timeout=2000) if hasattr(node, "input_value") else ""
        return {"status": "filled", "ref": int(ref),
                "verification": {"ok": value == str(text), "value": value}}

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
        return {"status": "closed"}

    @property
    def is_open(self) -> bool:
        return self.page is not None


SESSION = BrowserSession()
