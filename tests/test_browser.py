"""The browser tool: refs from a snapshot, and no page is launched in tests."""

from __future__ import annotations

import pytest


class FakePage:
    def __init__(self):
        self.url = "https://example.com/"
        self.clicked: list[int] = []
        self.filled: list[tuple[int, str]] = []

    def title(self):
        return "Example"

    def goto(self, url, wait_until="domcontentloaded", timeout=20000):
        self.url = url

    def locator(self, _selector):
        return FakeLocator(self)

    def wait_for_timeout(self, _ms):
        return None


class FakeNode:
    def __init__(self, page, index):
        self.page, self.index = page, index

    def get_attribute(self, name):
        return {"aria-label": f"Control {self.index}", "placeholder": "", "name": ""}.get(name, "")

    def inner_text(self, timeout=500):
        return f"Control {self.index}"

    def evaluate(self, _js):
        return "button"

    def click(self, timeout=8000):
        self.page.clicked.append(self.index)

    def fill(self, text, timeout=8000):
        self.page.filled.append((self.index, text))

    def input_value(self, timeout=2000):
        return self.page.filled[-1][1] if self.page.filled else ""


class FakeLocator:
    def __init__(self, page):
        self.page = page

    def count(self):
        return 3

    def nth(self, i):
        return FakeNode(self.page, i)


class FakeSession:
    def __init__(self):
        self.page = FakePage()
        self.closed = False

    def open(self, url):
        self.page.goto(url)
        return {"status": "opened", "url": self.page.url, "title": self.page.title()}

    def snapshot(self, limit=60):
        return {"status": "snapshot", "url": self.page.url, "title": self.page.title(),
                "count": 3, "elements": [{"ref": i, "tag": "button", "name": f"Control {i}"} for i in range(3)]}

    def click(self, ref):
        self.page.locator("x").nth(ref).click()
        return {"status": "clicked", "ref": ref, "url": self.page.url,
                "verification": {"changed": False, "url": self.page.url}}

    def fill(self, ref, text):
        node = self.page.locator("x").nth(ref)
        node.fill(text)
        return {"status": "filled", "ref": ref, "verification": {"ok": node.input_value() == text, "value": text}}

    def close(self):
        self.closed = True
        return {"status": "closed"}


@pytest.fixture()
def browser(core, monkeypatch):
    tools = core._tools()
    import hark.tools.browser as web

    fake = FakeSession()
    monkeypatch.setattr(web, "SESSION", fake)
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "browser_tools": True})
    return tools, fake


def test_browser_is_off_until_the_setting_is_on(home, core, monkeypatch):
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "browser_tools": False})
    out = core.run_server_tool("browser", {"action": "snapshot"})
    assert "turned off" in out.get("error", "")


def test_open_snapshot_click_and_fill_use_the_ref(browser, core):
    tools, fake = browser

    opened = core.run_server_tool("browser", {"action": "open", "url": "https://example.com"})
    assert opened["status"] == "opened" and fake.page.url == "https://example.com"

    snap = core.run_server_tool("browser", {"action": "snapshot"})
    assert snap["count"] == 3 and snap["elements"][1]["ref"] == 1

    core.run_server_tool("browser", {"action": "click", "ref": 1}, {"approved": True, "approval_source": "ui_click"})
    assert fake.page.clicked == [1]

    filled = core.run_server_tool("browser", {"action": "fill", "ref": 2, "text": "hello"},
                                  {"approved": True, "approval_source": "ui_click"})
    assert fake.page.filled == [(2, "hello")] and filled["verification"]["ok"] is True


def test_a_click_on_a_page_parks_for_approval(browser, core):
    _tools, _fake = browser

    out = core.run_server_tool("browser", {"action": "click", "ref": 0})

    assert out["status"] == "needs_approval" and out["tier"] == 2


def test_open_needs_an_http_url(browser, core):
    out = core.run_server_tool("browser", {"action": "open", "url": "file:///etc/passwd"})
    assert "http(s)" in out["error"]
