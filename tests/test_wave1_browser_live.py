"""Wave 1 Task 3 tests: URL auto-heal, Tier 0 web read, bsk live driver & same-tab media control."""

import json
import subprocess
import hark_core
import hark_tools
from hark.tools.bsk_driver import BskLiveDriver, normalize_http_url


def test_url_auto_heal_and_dangerous_scheme_rejection():
    url, err = normalize_http_url("github.com/Stxyu-p/hark")
    assert err is None and url == "https://github.com/Stxyu-p/hark"
    # Review Focus #2: reject dangerous schemes without prepending https://
    for bad in ("javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/html,hi", "vbscript:msgbox(1)"):
        u, e = normalize_http_url(bad)
        assert u is None and e is not None


def test_browser_tiers_read_tier0_unlabeled_tier2_destructive_tier4(monkeypatch):
    assert hark_core.DEFAULT_SETTINGS["browser_tools"] is True
    for act in ("open", "read", "scroll", "tabs", "switch_tab", "snapshot"):
        assert hark_tools._browser_tier({"action": act}, {}) == 0
    assert hark_tools._browser_tier({"action": "media_tab", "media_action": "seek", "seek": "+30"}, {}) == 1

    monkeypatch.setattr(
        "hark.tools.browser.SESSION.label_for_ref",
        lambda ref: {1: "Next chapter", 2: "", 3: "Delete account"}.get(int(ref), ""),
    )
    assert hark_tools._browser_tier({"action": "click", "ref": 1}, {}) == 0
    assert hark_tools._browser_tier({"action": "click", "ref": 2}, {}) == 2
    assert hark_tools._browser_tier({"action": "click", "ref": 3}, {}) == 4


def test_bsk_driver_media_tab_and_playwright_fallback_error():
    calls = []

    def fake_run(argv, **_kw):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "t1", "title": "Lo-fi - YouTube", "url": "https://www.youtube.com/watch?v=abc"}]),
                "",
            )
        return subprocess.CompletedProcess(
            argv, 0,
            json.dumps({"ok": True, "currentTime": 90, "duration": 240, "paused": False}),
            "",
        )

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    res = drv.media_tab("seek", seek="+30")
    assert res.get("ok") is True and any("evaluate" in c for c in calls)

    offline = BskLiveDriver(binary="", runner=fake_run)
    assert "bsk" in (offline.media_tab("status").get("error") or "").lower()


def test_bsk_cli_flags_and_validate_http_url_unified():
    import pytest

    # Important #5: _validate_http_url must also reject javascript:alert(document.domain) & bare http://
    for bad in ("javascript:alert(document.domain)", "file:///C:/Windows/win.ini", "http://"):
        with pytest.raises(ValueError):
            hark_tools._validate_http_url(bad)

    calls = []

    def fake_run(argv, **_kw):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "42", "scope": "user", "title": "Lo-fi - YouTube", "url": "https://www.youtube.com/watch?v=abc"}]),
                "",
            )
        if "tab" in argv and "borrow" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "session_id": "s9", "tab_id": "42"}), "")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True}), "")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    # fill must pass --value <text> [TARGET]
    drv.fill(3, "hello world")
    fill_cmd = [c for c in calls if "fill" in c][0]
    assert "--value" in fill_cmd and "hello world" in fill_cmd and "@e3" in fill_cmd

    # wheel must pass --delta-y=-600 (equals form so clap accepts negative values)
    drv.scroll("up", 600)
    wheel_cmd = [c for c in calls if "wheel" in c][0]
    assert "--delta-y=-600" in wheel_cmd

    # media_tab on user-scope tab must borrow it and evaluate with --unverified
    drv.media_tab("pause", site="youtube")
    assert any("borrow" in c and "42" in c for c in calls)
    eval_cmd = [c for c in calls if "evaluate" in c][0]
    assert "--unverified" in eval_cmd

    # search_in_tab on existing tab must navigate in-place via evaluate, not open a fresh tab
    open_before = len([c for c in calls if len(c) > 1 and c[1] == "open"])
    drv.media_tab("search_in_tab", query="lofi", site="youtube")
    open_after = len([c for c in calls if len(c) > 1 and c[1] == "open"])
    assert open_after == open_before


def test_bsk_switch_tab_reports_error_when_borrow_and_select_fail():
    calls = []

    def fake_run(argv, **_kw):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "42", "scope": "user", "title": "Target tab", "url": "https://example.com"}]),
                "",
            )
        if "tab" in argv and "borrow" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "borrow denied")
        if "tab" in argv and "select" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "select denied")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv._active_tab_url = "https://previous.example"
    result = drv.switch_tab("Target tab")

    assert "error" in result and "select denied" in result["error"]
    assert drv._active_tab_id is None
    assert drv.active_tab_url == "https://previous.example"
    assert any("borrow" in call for call in calls)
    assert any("select" in call for call in calls)


def test_bsk_switch_tab_falls_back_to_select_after_borrow_failure():
    def fake_run(argv, **_kw):
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "42", "scope": "user", "title": "Target tab", "url": "https://example.com"}]),
                "",
            )
        if "tab" in argv and "borrow" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "borrow unavailable")
        if "tab" in argv and "select" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.switch_tab("Target tab")

    assert result == {"status": "switched", "driver": "bsk", "tab_id": "42"}
    assert drv._active_tab_id == "42"
    assert drv.active_tab_url == "https://example.com"


def test_bsk_agent_tab_select_failure_is_not_reported_as_switched():
    calls = []

    def fake_run(argv, **_kw):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "agent-7", "scope": "agent", "title": "Agent tab"}]),
                "",
            )
        if "tab" in argv and "select" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "agent select denied")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.switch_tab("Agent tab")

    assert "error" in result and "agent select denied" in result["error"]
    assert drv._active_tab_id is None
    assert not any("borrow" in call for call in calls)


def test_bsk_media_tab_stops_when_tab_selection_fails():
    calls = []

    def fake_run(argv, **_kw):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{
                    "id": "media-1",
                    "scope": "user",
                    "title": "Lo-fi - YouTube",
                    "url": "https://www.youtube.com/watch?v=abc",
                }]),
                "",
            )
        if "tab" in argv and "borrow" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "borrow denied")
        if "tab" in argv and "select" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "select denied")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.media_tab("pause", site="youtube")

    assert "error" in result and "select denied" in result["error"]
    assert not any("evaluate" in call for call in calls)
    assert drv._active_tab_id is None


def test_bsk_borrow_waits_for_user_confirmation_window():
    calls = []
    borrow_timeouts = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "42", "scope": "user", "title": "Target tab"}]),
                "",
            )
        if "tab" in argv and "borrow" in argv:
            borrow_timeouts.append(kwargs["timeout"])
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps({"ok": True, "session_id": "s9", "tab_id": "42"}),
                "",
            )
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.switch_tab("Target tab")

    borrow_cmd = next(call for call in calls if "borrow" in call)
    assert "--timeout=60s" in borrow_cmd
    assert borrow_timeouts == [85.0]
    assert result == {"status": "switched", "driver": "bsk", "tab_id": "42"}


def test_bsk_borrow_process_timeout_does_not_fall_through_to_select():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "42", "scope": "user", "title": "Target tab"}]),
                "",
            )
        if "tab" in argv and "borrow" in argv:
            raise subprocess.TimeoutExpired(argv, timeout=85.0)
        raise AssertionError(f"Unexpected command after borrow timeout: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.switch_tab("Target tab")

    assert "error" in result and "timed out" in result["error"].lower()
    assert any("borrow" in call for call in calls)
    assert not any("select" in call for call in calls)
    assert drv._active_tab_id is None
