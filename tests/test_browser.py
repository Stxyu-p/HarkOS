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

    assert out["status"] == "needs_approval" and out["mutating"] is True


def test_open_needs_an_http_url(browser, core):
    out = core.run_server_tool("browser", {"action": "open", "url": "file:///etc/passwd"})
    assert "http(s)" in out["error"]



def test_browser_click_mutating_uses_the_snapshot_control_label(browser, core):
    _tools, fake = browser
    fake.label_for_ref = lambda ref: "Delete all"
    out = core.run_server_tool("browser", {"action": "click", "ref": 0})
    assert out["status"] == "needs_approval" and out["mutating"] is True


def test_browser_send_control_uses_outbound_approval(browser, core):
    _tools, fake = browser
    fake.label_for_ref = lambda ref: "Send message"
    out = core.run_server_tool("browser", {"action": "click", "ref": 0})
    assert out["status"] == "needs_approval" and out["mutating"] is True


def test_browser_unknown_control_keeps_conservative_approval(browser, core):
    _tools, fake = browser
    fake.label_for_ref = lambda ref: "Control 0"
    out = core.run_server_tool("browser", {"action": "click", "ref": 0})
    assert out["status"] == "needs_approval" and out["mutating"] is True


def test_browser_snapshot_refs_are_bound_to_captured_nodes():
    from hark.tools.browser import BrowserSession

    class Handle:
        def __init__(self, label):
            self.label, self.clicked = label, False
        def click(self, timeout=8000):
            self.clicked = True
        def is_visible(self):
            return True

    class Node:
        def __init__(self, handle):
            self.handle = handle
        def get_attribute(self, name):
            return self.handle.label if name == "aria-label" else ""
        def inner_text(self, timeout=500):
            return self.handle.label
        def element_handle(self, timeout=500):
            return self.handle
        def evaluate(self, _js):
            return "button"

    class Locator:
        def __init__(self, handles):
            self.handles = handles
        def count(self):
            return len(self.handles)
        def nth(self, i):
            return Node(self.handles[i])

    class Page:
        url = "https://example.com/"
        def __init__(self, handles):
            self.handles = handles
        def locator(self, _selector):
            return Locator(self.handles)
        def title(self):
            return "Example"
        def wait_for_timeout(self, _ms):
            pass

    original = Handle("Save")
    replacement = Handle("Delete")
    session = BrowserSession()
    session.page = Page([original])
    session.snapshot()
    session.page.handles = [replacement]
    result = session.click(0)

    assert original.clicked is True
    assert replacement.clicked is False
    assert result["verification"]["dispatched"] is True


def test_browser_snapshot_skips_hidden_nodes_and_renumbers_refs():
    """Round-6 gate: closed custom dropdowns must not advertise hidden options."""
    from hark.tools.browser import BrowserSession

    class Handle:
        def __init__(self, label):
            self.label = label
        def is_visible(self):
            return True

    class Node:
        def __init__(self, label, visible):
            self.label, self.visible = label, visible
        def is_visible(self):
            return self.visible
        def get_attribute(self, name):
            return self.label if name == "aria-label" else ""
        def inner_text(self, timeout=500):
            return self.label
        def element_handle(self, timeout=500):
            return Handle(self.label)
        def evaluate(self, _js):
            return "div"

    class Locator:
        def __init__(self, nodes):
            self.nodes = nodes
        def count(self):
            return len(self.nodes)
        def nth(self, i):
            return self.nodes[i]

    class Page:
        url = "https://example.com/"
        def __init__(self, nodes):
            self.nodes = nodes
        def title(self):
            return "Example"
        def locator(self, _selector):
            return Locator(self.nodes)

    session = BrowserSession()
    session.page = Page([
        Node("Combo", True),
        Node("Hidden Bangkok", False),
        Node("Hidden Chiang Mai", False),
        Node("Confirm", True),
    ])
    result = session.snapshot()

    assert result["count"] == 2
    assert result["elements"] == [
        {"ref": 0, "tag": "div", "name": "Combo"},
        {"ref": 1, "tag": "div", "name": "Confirm"},
    ]
    assert set(session._snapshot_handles) == {0, 1}
    assert session._snapshot_labels[1] == "Confirm"




def test_playwright_tabs_switch_and_media_without_live_bsk():
    """Playwright BrowserSession now implements tabs/switch_tab/media_tab
    natively (same shapes as the BSK driver), so the YouTube flow works
    with no live BSK bridge."""
    from hark.tools.browser import BrowserSession

    class Ctx:
        def __init__(self, pages):
            self.pages = pages

    class Page:
        def __init__(self, url, title, media=None):
            self.url = url
            self._title = title
            self._media = media or {}
            self.visited: list[str] = []

        def title(self):
            return self._title

        def goto(self, url, wait_until="domcontentloaded", timeout=20000):
            self.url = url
            self.visited.append(url)

        def evaluate(self, js):
            if "'status'" in js or '"status"' in js or "p.action === 'status'" in js:
                return {
                    "ok": True, "title": self._title, "paused": False,
                    "muted": False, "volume": 0.56, "currentTime": 2, "duration": 20,
                }
            if "list_tracks" in js:
                return {
                    "ok": True,
                    "tracks": [{"index": 1, "title": "lofi beats to study"}],
                    "title": self._title,
                }
            if "video/audio" in js or "document.querySelector('video" in js:
                return {
                    "ok": True, "title": self._title, "paused": False,
                    "muted": False, "volume": 0.56, "currentTime": 2, "duration": 20,
                }
            return {"ok": True}

        def wait_for_selector(self, selector, timeout=5000):
            return None

    yt = Page("https://www.youtube.com/watch?v=abc", "lofi - YouTube")
    other = Page("https://example.com/", "Example")
    session = BrowserSession()
    session.page = yt
    session._context = Ctx([yt, other])

    listed = session.tabs()
    assert listed["driver"] == "playwright" and listed["count"] == 2
    assert listed["tabs"][0]["active"] is True

    switched = session.switch_tab("example")
    assert switched["status"] == "switched" and session.page is other

    back = session.switch_tab(listed["tabs"][0]["id"])
    assert back["status"] == "switched" and session.page is yt

    ambiguous = session.switch_tab("o")
    assert "ambiguous" in (ambiguous.get("error") or "")

    tracks = session.media_tab("list_tracks", site="youtube")
    assert tracks["ok"] is True and tracks["tracks"][0]["index"] == 1

    down = session.media_tab("volume_down", site="youtube")
    assert down["ok"] is True and down["driver"] == "playwright"

    status = session.media_tab("status", site="youtube")
    assert status["paused"] is False


def test_playwright_media_search_opens_results_when_no_media_page():
    from hark.tools.browser import BrowserSession

    class Page:
        url = "https://example.com/"

        def title(self):
            return "Example"

        def goto(self, url, wait_until="domcontentloaded", timeout=20000):
            self.url = url

    session = BrowserSession()
    session.page = Page()
    session._context = None

    res = session.media_tab("search_in_tab", query="lofi beats", site="youtube")
    assert res["ok"] is True and "youtube.com/results" in res["url"]


def test_browser_requires_a_fresh_snapshot_after_an_action():
    from hark.tools.browser import BrowserSession

    class Handle:
        def click(self, timeout=8000):
            pass
        def is_visible(self):
            return True
    class Node:
        def __init__(self, handle): self.handle = handle
        def get_attribute(self, name): return "Save" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Save"
        def element_handle(self, timeout=500): return self.handle
        def evaluate(self, _js): return "button"
    class Locator:
        def __init__(self, handle): self.handle = handle
        def count(self): return 1
        def nth(self, i): return Node(self.handle)
    class Page:
        url = "https://example.com/"
        def locator(self, _selector): return Locator(self.handle)
        def title(self): return "Example"
        def wait_for_timeout(self, _ms): pass
        handle = Handle()

    session = BrowserSession()
    session.page = Page()
    session.snapshot()
    session.click(0)
    with pytest.raises(RuntimeError, match="Snapshot is stale"):
        session.click(0)


def test_browser_click_mutating_never_downgrades(monkeypatch):
    import hark_tools
    from hark.tools import browser as web

    monkeypatch.setattr(web.SESSION, "label_for_ref", lambda ref: "Publish" if ref == 0 else "Delete account")
    assert hark_tools._browser_mutating({"action": "click", "ref": 0}, {}) is True
    assert hark_tools._browser_mutating({"action": "click", "ref": 1}, {}) is True


def test_browser_session_serializes_concurrent_page_operations():
    import threading
    import time
    from hark.tools.browser import BrowserSession

    guard = threading.Lock()
    active = 0
    max_active = 0

    def touch():
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.03)
        with guard:
            active -= 1

    class Handle:
        def click(self, timeout=8000): pass

    class Node:
        def get_attribute(self, name): return "Save" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Save"
        def element_handle(self, timeout=500): return Handle()
        def evaluate(self, _js): return "button"

    class Locator:
        def count(self):
            touch()
            return 1
        def nth(self, index): return Node()

    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def evaluate(self, _js):
            touch()
            return "page text"
        def locator(self, _selector): return Locator()

    session = BrowserSession()
    session.page = Page()
    threads = [threading.Thread(target=session.read), threading.Thread(target=session.snapshot)]
    for thread in threads: thread.start()
    for thread in threads: thread.join(timeout=2)
    assert all(not thread.is_alive() for thread in threads)
    assert max_active == 1


def test_browser_session_invalidates_ref_when_click_result_is_ambiguous():
    from hark.tools.browser import BrowserActionOutcomeUnknown, BrowserSession

    calls = []
    class Handle:
        def click(self, timeout=8000):
            calls.append("click")
            raise RuntimeError("click timed out after dispatch")
    class Node:
        def get_attribute(self, name): return "Save" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Save"
        def element_handle(self, timeout=500): return Handle()
        def evaluate(self, _js): return "button"
    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()
    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()
        def wait_for_timeout(self, _ms): pass

    session = BrowserSession()
    session.page = Page()
    session.snapshot()
    with pytest.raises(BrowserActionOutcomeUnknown, match="after dispatch") as caught:
        session.click(0)
    assert caught.value.action == "click"
    with pytest.raises(RuntimeError, match="Snapshot is stale"):
        session.click(0)
    assert calls == ["click"]


def test_browser_tool_returns_non_retryable_unknown_outcome_for_playwright_click(monkeypatch):
    import hark_tools
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    class Handle:
        def click(self, timeout=8000):
            raise RuntimeError("click timed out after dispatch")
    class Node:
        def get_attribute(self, name): return "Save" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Save"
        def element_handle(self, timeout=500): return Handle()
        def evaluate(self, _js): return "button"
    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()
    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()

    session = BrowserSession()
    session.page = Page()
    monkeypatch.setattr(web, "SESSION", session)

    assert hark_tools.v3_browser({"action": "snapshot"})["status"] == "snapshot"
    result = hark_tools.v3_browser({"action": "click", "ref": 0})

    assert result["code"] == "browser_action_outcome_unknown"
    assert result["retry_safe"] is False
    assert result["retryable"] is False
    assert result["recovery_action"] == "snapshot_and_inspect"
    assert result["dispatch_state"] == "unknown"
    assert result["verification"] == {
        "command_completed": False,
        "reported_ok": None,
        "effect_confirmed": False,
        "verification_level": "unknown",
    }


def test_browser_session_marks_fill_failure_as_unsafe_to_retry():
    from hark.tools.browser import BrowserActionOutcomeUnknown, BrowserSession

    class Handle:
        def fill(self, text, timeout=8000):
            raise RuntimeError("fill timed out after dispatch")
    class Node:
        def get_attribute(self, name): return "Search" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Search"
        def element_handle(self, timeout=500): return Handle()
        def evaluate(self, _js): return "input"
    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()
    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()

    session = BrowserSession()
    session.page = Page()
    session.snapshot()

    with pytest.raises(BrowserActionOutcomeUnknown) as caught:
        session.fill(0, "query")

    assert caught.value.action == "fill"
    failure = caught.value.as_result()
    assert failure["dispatch_state"] == "unknown"
    assert failure["driver"] == "playwright"
    assert failure["ref"] == 0
    with pytest.raises(RuntimeError, match="Snapshot is stale"):
        session.fill(0, "query")



def test_browser_session_completed_click_uses_shared_action_contract():
    from hark.tools.browser import BrowserSession

    class Handle:
        def click(self, timeout=8000): pass
        def is_visible(self): return True
    class Node:
        def get_attribute(self, name): return "Save" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Save"
        def element_handle(self, timeout=500): return Handle()
        def evaluate(self, _js): return "button"
    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()
    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()
        def wait_for_timeout(self, _ms): pass

    session = BrowserSession()
    session.page = Page()
    session.snapshot()
    result = session.click(0)

    assert result["driver"] == "playwright"
    assert result["url"] == "https://example.com/"
    assert result["outcome"] == "command_completed_unverified"
    assert result["dispatch_state"] == "dispatched"
    assert result["retry_safe"] is False
    assert result["verification"]["command_completed"] is True
    assert result["verification"]["effect_confirmed"] is False
    assert result["verification"]["dispatched"] is True
    # Round-3 chaos finding: the click consumed the snapshot but the result
    # never said so — callers burned a second call to learn refs were dead.
    assert result.get("snapshot_consumed") is True


def test_browser_session_back_and_reload_report_consumed_snapshot():
    from hark.tools.browser import BrowserSession

    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def go_back(self, wait_until=None, timeout=None): return object()
        def go_forward(self, wait_until=None, timeout=None): return object()
        def reload(self, wait_until=None, timeout=None): pass

    session = BrowserSession()
    session.page = Page()
    assert session.back().get("snapshot_consumed") is True
    assert session.forward().get("snapshot_consumed") is True
    assert session.reload().get("snapshot_consumed") is True


def test_browser_session_completed_fill_confirms_observed_value():
    from hark.tools.browser import BrowserSession

    class Handle:
        value = ""
        def fill(self, text, timeout=8000): self.value = text
        def input_value(self, timeout=2000): return self.value
    handle = Handle()
    class Node:
        def get_attribute(self, name): return "Search" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Search"
        def element_handle(self, timeout=500): return handle
        def evaluate(self, _js): return "input"
    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()
    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()

    session = BrowserSession()
    session.page = Page()
    session.snapshot()
    result = session.fill(0, "query")

    assert result["driver"] == "playwright"
    assert result["outcome"] == "effect_confirmed"
    assert result["dispatch_state"] == "dispatched"
    assert result["verification"]["command_completed"] is True
    assert result["verification"]["effect_confirmed"] is True
    assert result["verification"]["verification_level"] == "effect_confirmed"
    assert result["verification"]["value"] == "query"



def test_browser_fill_does_not_confirm_empty_value_without_readback_support():
    from hark.tools.browser import BrowserSession

    class Handle:
        def fill(self, text, timeout=8000): pass
    handle = Handle()
    class Node:
        def get_attribute(self, name): return "Search" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Search"
        def element_handle(self, timeout=500): return handle
        def evaluate(self, _js): return "input"
    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()
    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()

    session = BrowserSession()
    session.page = Page()
    session.snapshot()
    result = session.fill(0, "")

    assert result["outcome"] == "command_completed_unverified"
    assert result["verification"]["effect_confirmed"] is False
    assert result["verification"]["value_observed"] is False



def test_browser_tool_reports_stale_playwright_ref_as_pre_dispatch_rejection(monkeypatch):
    import hark_tools
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    class Page:
        url = "https://example.com/"
        def title(self): return "Example"

    session = BrowserSession()
    session.page = Page()
    monkeypatch.setattr(web, "SESSION", session)

    result = hark_tools.v3_browser({"action": "click", "ref": 0})

    assert result["code"] == "browser_action_rejected_before_dispatch"
    assert result["outcome"] == "rejected_before_dispatch"
    assert result["dispatch_state"] == "not_dispatched"
    assert result["action_dispatched"] is False
    assert result["driver"] == "playwright"
    assert result["recovery_action"] == "snapshot_and_inspect"


def _fill_probe_session(kind: str):
    """Round-4 probe session: Handle.evaluate returns the kind string."""
    from hark.tools.browser import BrowserSession

    class Handle:
        def __init__(self): self.filled = None
        def fill(self, text, timeout=8000):
            self.filled = text
            raise AssertionError("fill must not dispatch for rejected kinds")
        def input_value(self, timeout=2000): return self.filled or ""
        def evaluate(self, _js): return kind

    handle = Handle()

    class Node:
        def get_attribute(self, name): return "X" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "X"
        def element_handle(self, timeout=500): return handle
        def evaluate(self, _js): return kind

    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()

    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()

    session = BrowserSession()
    session.page = Page()
    session.snapshot()
    return session, handle


def test_browser_fill_rejects_select_password_readonly_disabled_before_dispatch():
    from hark.tools.browser import BrowserActionRejected

    cases = [
        ("select|select-one|||", "select"),
        ("input|password|||", "password"),
        ("input|text|ro||", "readonly"),
        ("input|text||dis|", "disabled"),
    ]
    for kind, needle in cases:
        session, handle = _fill_probe_session(kind)
        with pytest.raises(BrowserActionRejected, match=needle):
            session.fill(0, "x")
        assert handle.filled is None
        # Rejection must NOT consume the snapshot: caller can swap action.
        assert 0 in session._snapshot_handles


def test_browser_snapshot_on_blank_page_says_no_page_open():
    from hark.tools.browser import BrowserSession

    class Page:
        url = "about:blank"
        def title(self): return ""
        def locator(self, _selector): raise AssertionError("must short-circuit")

    session = BrowserSession()
    session.page = Page()
    result = session.snapshot()

    assert result["count"] == 0
    assert "no page is open" in str(result.get("note") or "")


def _select_probe_session(options):
    """Round-5 probe session: one native-select handle with fixed options."""
    from hark.tools.browser import BrowserSession

    class Handle:
        def __init__(self):
            self.selected = None
            self.value = ""
        def select_option(self, value=None, timeout=8000):
            self.selected = value
            self.value = value or ""
        def input_value(self, timeout=2000):
            return self.value
        def evaluate(self, _js):
            return options

    handle = Handle()

    class Node:
        def get_attribute(self, name): return "Pick" if name == "aria-label" else ""
        def inner_text(self, timeout=500): return "Pick"
        def element_handle(self, timeout=500): return handle
        def evaluate(self, _js): return "select"

    class Locator:
        def count(self): return 1
        def nth(self, index): return Node()

    class Page:
        url = "https://example.com/"
        def title(self): return "Example"
        def locator(self, _selector): return Locator()

    session = BrowserSession()
    session.page = Page()
    session.snapshot()
    return session, handle


def test_browser_select_accepts_label_and_value_and_confirms_value():
    options = [
        {"value": "", "label": "--pick--", "disabled": False},
        {"value": "a", "label": "Alpha", "disabled": False},
        {"value": "b", "label": "Beta", "disabled": False},
    ]
    for wanted in ("Beta", "b", "beta"):
        session, handle = _select_probe_session(options)
        result = session.select(0, wanted)
        assert handle.selected == "b"
        assert result["outcome"] == "effect_confirmed"
        assert result["verification"]["ok"] is True
        assert result["verification"]["value"] == "b"
        assert result["verification"]["label"] == "Beta"
        assert result["snapshot_consumed"] is True


def test_browser_select_rejects_unknown_disabled_and_non_select_before_dispatch():
    from hark.tools.browser import BrowserActionRejected

    options = [
        {"value": "a", "label": "Alpha", "disabled": False},
        {"value": "x", "label": "Locked", "disabled": True},
    ]
    session, handle = _select_probe_session(options)
    with pytest.raises(BrowserActionRejected, match="no option matching 'nope'"):
        session.select(0, "nope")
    assert handle.selected is None
    assert 0 in session._snapshot_handles

    session, handle = _select_probe_session(options)
    with pytest.raises(BrowserActionRejected, match="disabled"):
        session.select(0, "Locked")
    assert handle.selected is None
    assert 0 in session._snapshot_handles

    session, handle = _select_probe_session([])
    with pytest.raises(BrowserActionRejected, match="does not point to a native"):
        session.select(0, "Alpha")
    assert handle.selected is None
    assert 0 in session._snapshot_handles


def test_browser_select_rejects_ambiguous_label_before_dispatch():
    from hark.tools.browser import BrowserActionRejected

    options = [
        {"value": "a1", "label": "Same", "disabled": False},
        {"value": "a2", "label": "Same", "disabled": False},
    ]
    session, handle = _select_probe_session(options)
    with pytest.raises(BrowserActionRejected, match="ambiguous"):
        session.select(0, "Same")
    assert handle.selected is None
    assert 0 in session._snapshot_handles
