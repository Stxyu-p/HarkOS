"""AUTO (YOLO) approval mode + hybrid browser provider pinning.

Binary approval gate: confirm mode parks every mutating action; yolo mode
auto-runs mutating actions without parking and stamps approval_source=auto_yolo.
Browser hybrid: the live BSK bridge (real Chrome) is used when available,
otherwise Playwright. The provider is pinned per session; refs never cross
providers, and BSK-only actions fail closed instead of migrating.
"""

from __future__ import annotations


# -- settings -----------------------------------------------------------------

def test_new_settings_default_to_confirm_and_auto_hybrid(core):
    assert core.DEFAULT_SETTINGS["approval_mode"] == "confirm"
    assert core.DEFAULT_SETTINGS["browser_provider"] == "auto"


def test_settings_enums_clamp_and_reject_bogus_values():
    from hark.core.settings import normalize_settings, validate_settings_patch

    cleaned = normalize_settings({"approval_mode": "bogus", "browser_provider": "bogus"})
    assert cleaned["approval_mode"] == "confirm"
    assert cleaned["browser_provider"] == "auto"

    ok = validate_settings_patch(
        {"approval_mode": "yolo", "browser_provider": "bsk"},
        current_settings_fn=lambda: {}, personas_fn=lambda s: {},
    )
    assert ok == {"approval_mode": "yolo", "browser_provider": "bsk"}

    import pytest
    with pytest.raises(ValueError):
        validate_settings_patch(
            {"approval_mode": "everything"},
            current_settings_fn=lambda: {}, personas_fn=lambda s: {},
        )


# -- pipeline YOLO --------------------------------------------------------------

class _FakeQueue:
    def __init__(self):
        self.parked = []

    def propose(self, action, summary, detail="", mutating=True, payload=None, *, callback=None, test_proof=None):
        self.parked.append({"action": action, "mutating": mutating, "callback": callback})
        return type("Item", (), {"id": "a1", "mutating": mutating, "summary": summary})()


def _pipeline_with_mutating(mutating, approval_mode):
    from hark.tools.registry import ToolPipeline, ToolRegistry, ToolSpec

    seen = []
    reg = ToolRegistry()
    reg.register(ToolSpec(
        name="fake", description="fake", label="Fake", mutating=mutating,
        handler=lambda args, ctx: seen.append(dict(ctx)) or {"ok": True},
    ))
    queue = _FakeQueue()
    pipe = ToolPipeline(reg, settings_provider=lambda: {"approval_mode": approval_mode},
                        approval_queue=queue)
    return pipe, seen, queue


def test_yolo_auto_runs_mutating_without_parking():
    pipe, seen, queue = _pipeline_with_mutating(True, "yolo")
    out = pipe.execute("fake", {})
    assert out == {"ok": True}, out
    assert seen and seen[0].get("approved") is True
    assert seen[0].get("approval_source") == "auto_yolo"
    assert queue.parked == []


def test_free_action_runs_in_confirm_mode():
    pipe, seen, queue = _pipeline_with_mutating(False, "confirm")
    out = pipe.execute("fake", {})
    assert out == {"ok": True}, out
    assert seen and not seen[0].get("approved")
    assert queue.parked == []


def test_confirm_mode_still_parks_mutating():
    pipe, seen, queue = _pipeline_with_mutating(True, "confirm")
    out = pipe.execute("fake", {})
    assert out["status"] == "needs_approval" and out["mutating"] is True
    assert seen == [] and queue.parked


def test_yolo_files_write_applies_without_a_click(home, core, monkeypatch):
    root = home.path / "proj"
    root.mkdir()
    target = root / "a.md"
    target.write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(core, "load_settings", lambda: {
        **core.DEFAULT_SETTINGS, "project_root": str(root), "file_tools": True,
        "approval_mode": "yolo",
    })

    out = core.run_server_tool("files", {"action": "write", "path": "a.md",
                                         "old": "hello", "new": "bye"})

    assert out["status"] == "applied", out
    assert target.read_text(encoding="utf-8") == "bye\n"
    backups = list(root.glob("a.md.bak-*"))
    assert backups, "the .bak snapshot must still be written in YOLO mode"


def test_yolo_browser_click_runs_without_parking(core, monkeypatch):
    import hark.tools.browser as web

    class _FakePage:
        url = "https://example.com/"
        clicked: list = []

        def title(self):
            return "Example"

    class _FakeSession:
        def __init__(self):
            self.page = _FakePage()

        def label_for_ref(self, ref):
            return "Delete account"

        def click(self, ref):
            self.page.clicked.append(ref)
            return {"status": "clicked", "ref": ref, "url": self.page.url}

    fake = _FakeSession()
    monkeypatch.setattr(web, "SESSION", fake)
    monkeypatch.setattr(core, "load_settings", lambda: {
        **core.DEFAULT_SETTINGS, "browser_tools": True, "approval_mode": "yolo",
    })

    out = core.run_server_tool("browser", {"action": "click", "ref": 0})

    assert out.get("status") != "needs_approval", out
    assert fake.page.clicked == [0], "mutating click should run in YOLO mode"


# -- browser provider pinning ---------------------------------------------------

def _provider_session(monkeypatch, live_bsk):
    """Real BrowserSession + fake live-BSK resolver injected into the dispatch layer."""
    import hark_tools
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    session = BrowserSession()
    monkeypatch.setattr(web, "SESSION", session)
    twisted_bsk = {"calls": []}

    class FakeBsk:
        def open(self, url):
            twisted_bsk["calls"].append(url)
            return {"status": "opened", "url": url, "driver": "bsk"}

    live = FakeBsk() if live_bsk else None
    monkeypatch.setattr(hark_tools, "_use_live_bsk", lambda _web: live)

    pw_calls = []
    monkeypatch.setattr(
        session, "open",
        lambda url: pw_calls.append(url) or {"status": "opened", "url": url, "driver": "playwright"},
    )
    return hark_tools, session, pw_calls, twisted_bsk["calls"]


def test_live_bsk_open_pins_bsk(monkeypatch):
    hark_tools, session, pw_calls, bsk_calls = _provider_session(monkeypatch, live_bsk=True)

    out = hark_tools.v3_browser({"action": "open", "url": "https://example.com"}, {})

    assert out["driver"] == "bsk"
    assert bsk_calls == ["https://example.com"] and pw_calls == []
    assert getattr(session, "_hark_browser_provider") == "bsk"


def test_offline_bsk_open_pins_playwright(monkeypatch):
    hark_tools, session, pw_calls, bsk_calls = _provider_session(monkeypatch, live_bsk=False)

    out = hark_tools.v3_browser({"action": "open", "url": "https://example.com"}, {})

    assert out["driver"] == "playwright"
    assert pw_calls == ["https://example.com"] and bsk_calls == []
    assert getattr(session, "_hark_browser_provider") == "playwright"


def test_bsk_only_action_fails_closed_without_live_bsk(monkeypatch):
    hark_tools, session, pw_calls, bsk_calls = _provider_session(monkeypatch, live_bsk=False)

    out = hark_tools.v3_browser({"action": "tabs"}, {})

    assert out.get("code") == "browser_provider_unavailable", out
    assert not hasattr(session, "_hark_browser_provider")


# -- Playwright snapshot find + click ladder -------------------------------------

class _Handle:
    def __init__(self, label):
        self.label, self.clicked = label, False

    def click(self, timeout=8000):
        self.clicked = True

    def is_visible(self):
        return True


class _Node:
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


class _Locator:
    def __init__(self, handles):
        self.handles = handles

    def count(self):
        return len(self.handles)

    def nth(self, i):
        return _Node(self.handles[i])


class _Page:
    url = "https://example.com/"

    def __init__(self, handles):
        self.handles = handles

    def locator(self, _selector):
        return _Locator(self.handles)

    def title(self):
        return "Example"

    def wait_for_timeout(self, _ms):
        pass


def _session_with_labels(labels):
    from hark.tools.browser import BrowserSession

    handles = [_Handle(label) for label in labels]
    session = BrowserSession()
    session.page = _Page(handles)
    return session, handles


def test_snapshot_refs_stay_bound_and_clickable():
    import pytest
    from hark.tools.browser import BrowserActionRejected

    session, handles = _session_with_labels(["Save", "Delete account", "Settings"])

    out = session.snapshot()
    assert out["count"] == 3
    assert [e["name"] for e in out["elements"]] == ["Save", "Delete account", "Settings"]
    assert [e["ref"] for e in out["elements"]] == [0, 1, 2]

    res = session.click(1)
    assert handles[1].clicked is True and handles[0].clicked is False
    assert res["status"] == "clicked"

    # Snapshot is consumed by the click; stale refs must refuse.
    with pytest.raises(BrowserActionRejected):
        session.click(1)
