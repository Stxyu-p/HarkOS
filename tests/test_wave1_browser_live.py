"""Wave 1 Task 3 tests: URL auto-heal, Tier 0 web read, bsk live driver & same-tab media control."""

import json
import subprocess
import threading
import time

import pytest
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


def test_browser_open_refusal_names_the_tool_to_use_instead():
    """A refusal that does not say what to do instead is why 'browser open file:' looped 78 times."""
    for bad, needle in (
        ("file:///C:/Windows/win.ini", "act(action='open'"),
        ("C:/Users/x/page.html", "files(action='read'"),
        ("", "url=<http(s) url"),
    ):
        res = hark_core.run_server_tool("browser", {"action": "open", "url": bad}, {})
        assert "error" in res, res
        assert needle in res["error"], res["error"]


def test_browser_mutating_reads_free_unlabeled_and_destructive_mutating(monkeypatch):
    assert hark_core.DEFAULT_SETTINGS["browser_tools"] is True
    for act in ("open", "read", "scroll", "tabs", "switch_tab", "snapshot"):
        assert hark_tools._browser_mutating({"action": act}, {}) is False
    assert hark_tools._browser_mutating({"action": "media_tab", "media_action": "seek", "seek": "+30"}, {}) is False

    monkeypatch.setattr(
        "hark.tools.browser.SESSION.label_for_ref",
        lambda ref: {1: "Next chapter", 2: "", 3: "Delete account"}.get(int(ref), ""),
    )
    assert hark_tools._browser_mutating({"action": "click", "ref": 1}, {}) is False
    assert hark_tools._browser_mutating({"action": "click", "ref": 2}, {}) is True
    assert hark_tools._browser_mutating({"action": "click", "ref": 3}, {}) is True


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
        if "tab" in argv and "borrow" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "session_id": "s1"}), "")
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
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e3","name":"Input"}]}', "")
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
    # Refs must come from a fresh snapshot before fill.
    drv.snapshot()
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

    assert "error" in result and "borrow denied" in result["error"]
    assert drv._active_tab_id is None
    assert drv.active_tab_url == "https://previous.example"
    assert any("borrow" in call for call in calls)
    assert not any("select" in call for call in calls)


def test_bsk_switch_tab_does_not_fallback_after_unclassified_borrow_failure():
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
            return subprocess.CompletedProcess(argv, 1, "", "bridge internal error")
        raise AssertionError(f"Unexpected command after failed borrow: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.switch_tab("Target tab")
    assert "error" in result and "bridge internal error" in result["error"]
    assert any("borrow" in call for call in calls)
    assert not any("select" in call for call in calls)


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

    assert "error" in result and "borrow denied" in result["error"]
    assert not any("select" in call for call in calls)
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


def test_bsk_unknown_tab_is_not_selected():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps([{"id": "42", "title": "Known"}]), "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.switch_tab("not-listed")
    assert "error" in result and "No matching tab" in result["error"]
    assert not any("select" in call for call in calls)


def test_bsk_snapshot_caps_refs_and_clears_old_labels():
    snapshots = [
        {"nodes": [{"ref": "@e1", "name": "Save"}, {"ref": "@e2", "name": "Delete"}, {"ref": "@e3", "name": "Cancel"}]},
        {"nodes": []},
    ]

    def fake_run(argv, **_kwargs):
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps(snapshots.pop(0)), "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    first = drv.snapshot(limit=2)
    assert len(first["data"]["nodes"]) == 2
    assert drv.label_for_ref(1) == "Save"
    assert drv.label_for_ref(2) == "Delete"
    assert drv.label_for_ref(3) == ""

    second = drv.snapshot(limit=2)
    assert second["data"]["nodes"] == []
    assert drv.label_for_ref(1) == ""
    assert drv.label_for_ref(2) == ""


def test_bsk_refs_are_invalidated_after_click_and_require_new_snapshot():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Save"}]}', "")
        if "click" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true,"status":"clicked"}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    assert drv.label_for_ref(1) == "Save"
    clicked = drv.click(1)
    assert clicked["status"] == "clicked"
    assert drv.label_for_ref(1) == ""
    before = len(calls)
    stale = drv.click(1)
    assert "error" in stale and "fresh snapshot" in stale["error"].lower()
    assert stale["code"] == "browser_action_rejected_before_dispatch"
    assert stale["outcome"] == "rejected_before_dispatch"
    assert stale["dispatch_state"] == "not_dispatched"
    assert stale["action_dispatched"] is False
    assert len(calls) == before


def test_bsk_failed_json_click_is_not_reported_as_success():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Delete"}]}', "")
        if "click" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":false,"error":"stale element"}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    result = drv.click(1)
    assert result.get("error") == "stale element"


def test_bsk_commands_are_serialized():
    guard = threading.Lock()
    active = 0
    max_active = 0

    def fake_run(argv, **_kwargs):
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.03)
        with guard:
            active -= 1
        return subprocess.CompletedProcess(argv, 0, '{"ok":true,"text":"ok"}', "")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    threads = [
        threading.Thread(target=drv.read),
        threading.Thread(target=drv.scroll),
        threading.Thread(target=drv.snapshot),
    ]
    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join(timeout=2)
    assert max_active == 1


def test_bsk_ambiguous_tab_target_requires_exact_id():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps([
                {"id": "a", "title": "GitHub Issues", "url": "https://github.com/a/issues"},
                {"id": "b", "title": "GitHub Pull Requests", "url": "https://github.com/b/pulls"},
            ]), "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.switch_tab("github")
    assert "error" in result and "ambiguous" in result["error"].lower()
    assert not any("borrow" in call or "select" in call for call in calls)


def test_bsk_scroll_invalidates_snapshot_refs():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Save"}]}', "")
        if "wheel" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    assert drv.label_for_ref(1) == "Save"
    assert drv.scroll("down")["status"] == "scrolled"
    assert drv.label_for_ref(1) == ""
    assert "error" in drv.click(1)


def test_bsk_snapshot_without_node_array_does_not_add_null_key():
    def fake_run(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 0, '{"url":"https://example.com","title":"Example"}', "")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.snapshot()
    assert "error" not in result
    assert None not in result["data"]
    assert result["returned_count"] == 0


def test_bsk_media_action_invalidates_refs_and_surfaces_failure():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps([
                {"id": "m1", "scope": "user", "title": "YouTube", "url": "https://www.youtube.com/watch?v=1"}
            ]), "")
        if "tab" in argv and "borrow" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true,"session_id":"s1"}', "")
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Pause"}]}', "")
        if "evaluate" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":false,"error":"No video/audio element found in tab."}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    assert drv.label_for_ref(1) == "Pause"
    result = drv.media_tab("pause", site="youtube")
    assert result.get("error") == "No video/audio element found in tab."
    assert drv.label_for_ref(1) == ""



def test_bsk_status_json_false_is_not_available():
    def fake_run(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 0, '{"ok":false,"error":"bridge disconnected"}', "")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    assert drv.available(force=True) is False


def test_bsk_tabs_preserves_expired_session_diagnostic():
    def fake_run(argv, **_kwargs):
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"daemon_version":"0.6.0"}', "")
        return subprocess.CompletedProcess(
            argv, 0,
            json.dumps({"code": "not_found", "message": "session 'bchr' has ended (session_window_closed); run bsk open first"}),
            "",
        )

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.tabs()
    assert result.get("error_type") == "session_expired"
    assert result.get("retryable") is False
    assert result.get("recovery_action") == "open_url"
    assert "session_window_closed" in result.get("error", "")


def test_bsk_expired_session_invalidates_cached_state_and_returns_recovery_guidance():
    def fake_run(argv, **_kwargs):
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"daemon_version":"0.6.0"}', "")
        return subprocess.CompletedProcess(
            argv, 0,
            json.dumps({"code": "not_found", "message": "session 'bchr' has ended (session_window_closed); run bsk open first"}),
            "",
        )

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv._session_id = "expired"
    drv._active_tab_id = "42"
    drv._active_tab_url = "https://stale.example"
    drv._snapshot_refs = {1, 2}
    drv._ref_labels = {1: "Submit"}

    result = drv.tabs()

    assert result["error_type"] == "session_expired"
    assert result["retryable"] is False
    assert result["recovery_action"] == "open_url"
    assert drv._session_id is None
    assert drv._active_tab_id is None
    assert drv.active_tab_url == ""
    assert drv._snapshot_refs == set()
    assert drv._ref_labels == {}


def test_bsk_read_propagates_expired_session_as_non_retryable():
    def fake_run(argv, **_kwargs):
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"daemon_version":"0.6.0"}', "")
        return subprocess.CompletedProcess(
            argv, 0,
            json.dumps({"code": "not_found", "message": "session has ended (session_window_closed)"}),
            "",
        )

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.read()

    assert result["error_type"] == "session_expired"
    assert result["retryable"] is False
    assert result["recovery_action"] == "open_url"


def test_bsk_media_tab_propagates_expired_session_instead_of_claiming_no_media_tab():
    def fake_run(argv, **_kwargs):
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"daemon_version":"0.6.0"}', "")
        return subprocess.CompletedProcess(
            argv, 0,
            json.dumps({"code": "not_found", "message": "session has ended (session_window_closed)"}),
            "",
        )

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    result = drv.media_tab("pause", site="youtube")

    assert result["error_type"] == "session_expired"
    assert result["retryable"] is False


def test_bsk_open_reports_expired_session_when_fresh_session_also_fails():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(
            argv, 0,
            json.dumps({"code": "not_found", "message": "session has ended (session_window_closed)"}),
            "",
        )

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv._session_id = "old"
    result = drv.open("https://example.com")

    assert result["error_type"] == "session_expired"
    assert result["retryable"] is False
    assert result["recovery_action"] == "open_url"
    assert len(calls) == 2
    assert drv._session_id is None


def test_bsk_open_recovers_once_from_a_stale_session():
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        if "--session" in argv:
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"code": "not_found", "message": "session 'old' has ended (session_window_closed)"}), "",
            )
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"ok": True, "session_id": "fresh", "url": "https://example.com/"}), "",
        )

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv._session_id = "old"
    result = drv.open("https://example.com")
    assert result["status"] == "opened"
    assert result["session_recovered"] is True
    assert drv._session_id == "fresh"
    assert len(calls) == 2
    assert "--session" in calls[0]
    assert "--session" not in calls[1]


def test_bsk_click_timeout_consumes_snapshot_ref_and_marks_action_unsafe_to_retry():
    calls = []
    def fake_run(argv, **_kwargs):
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Submit"}]}', "")
        if "click" in argv:
            calls.append(argv)
            raise subprocess.TimeoutExpired(argv, timeout=10.0)
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    first = drv.click(1)
    second = drv.click(1)
    click_call = next(call for call in calls if "click" in call)
    assert "--expect" not in click_call  # name alone is not exact observed text
    assert "timed out" in first.get("error", "").lower()
    assert first.get("code") == "browser_action_outcome_unknown"
    assert first.get("outcome") == "unknown"
    assert first.get("dispatch_state") == "unknown"
    assert first.get("driver") == "bsk"
    assert first.get("ref") == "@e1"
    assert first.get("verification", {}).get("verification_level") == "unknown"
    assert first.get("retry_safe") is False
    assert first.get("retryable") is False
    assert first.get("recovery_action") == "snapshot_and_inspect"
    assert "fresh snapshot" in second.get("error", "").lower()
    assert len(calls) == 1


def test_bsk_fill_timeout_marks_action_unsafe_to_retry():
    def fake_run(argv, **_kwargs):
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Search"}]}', "")
        if "fill" in argv:
            raise subprocess.TimeoutExpired(argv, timeout=10.0)
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    result = drv.fill(1, "query")

    assert result.get("code") == "browser_action_outcome_unknown"
    assert result.get("outcome") == "unknown"
    assert result.get("dispatch_state") == "unknown"
    assert result.get("verification", {}).get("verification_level") == "unknown"
    assert result.get("retry_safe") is False
    assert result.get("retryable") is False
    assert result.get("recovery_action") == "snapshot_and_inspect"


def test_bsk_media_tab_requires_an_exact_allowed_host():
    tabs = [{"id": "bad", "title": "Fake YouTube", "url": "https://youtube.com.attacker.example/watch", "audible": True}]
    def fake_run(argv, **_kwargs):
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps(tabs), "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    assert drv._find_media_tab(site="youtube") is None
    assert drv._find_media_tab(site="spotify") is None
    assert drv._find_media_tab(site="auto") == tabs[0]


def test_bsk_click_success_distinguishes_command_ack_from_effect_confirmation():
    def fake_run(argv, **_kwargs):
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Open details"}]}', "")
        if "click" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    result = drv.click(1)

    assert result["status"] == "clicked"
    assert result["outcome"] == "command_completed_unverified"
    assert result["dispatch_state"] == "dispatched"
    assert result["retry_safe"] is False
    assert result["retryable"] is False
    assert result["recovery_action"] == "snapshot_and_inspect"
    assert result["verification"] == {
        "command_completed": True,
        "reported_ok": True,
        "effect_confirmed": False,
        "verification_level": "command_acknowledged",
    }


def test_bsk_fill_success_distinguishes_command_ack_from_effect_confirmation():
    def fake_run(argv, **_kwargs):
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"nodes":[{"ref":"@e1","name":"Search"}]}', "")
        if "fill" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    result = drv.fill(1, "query")

    assert result["outcome"] == "command_completed_unverified"
    assert result["verification"]["command_completed"] is True
    assert result["verification"]["reported_ok"] is True
    assert result["verification"]["effect_confirmed"] is False
    assert result["dispatch_state"] == "dispatched"
    assert result["retry_safe"] is False


def test_bsk_click_pins_observed_target_text_as_precondition():
    calls = []
    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"nodes": [
                {"ref": "@e4", "name": "Open details", "text": "Open details"},
            ]}), "")
        if "click" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    drv.click(4)

    click_cmd = next(call for call in calls if "click" in call)
    assert "--expect" in click_cmd
    expected = json.loads(click_cmd[click_cmd.index("--expect") + 1])
    assert expected == [{"target": "@e4", "field": "text", "equals": "Open details"}]


def test_bsk_click_skips_oversized_text_precondition():
    calls = []
    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"nodes": [
                {"ref": "@e2", "name": "Long content", "text": "x" * 257},
            ]}), "")
        if "click" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    drv.click(2)

    click_cmd = next(call for call in calls if "click" in call)
    assert "--expect" not in click_cmd


@pytest.mark.parametrize("code", ["precondition_failed", "precondition_invalid"])
@pytest.mark.parametrize("returncode", [0, 2])
def test_bsk_click_precondition_rejection_requires_fresh_observation(code, returncode):
    calls = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"nodes": [
                {"ref": "@e1", "name": "Delete", "text": "Delete"},
            ]}), "")
        if "click" in argv:
            payload = {
                "code": code,
                "message": "target text did not match the expected value",
                "expected": "Delete",
                "actual": "Archive",
            }
            return subprocess.CompletedProcess(argv, returncode, json.dumps(payload), "")
        raise AssertionError(f"Unexpected command: {argv}")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv.snapshot()
    result = drv.click(1)

    assert result["code"] == code
    assert result["outcome"] == "rejected_before_dispatch"
    assert result["dispatch_state"] == "not_dispatched"
    assert result["verification"]["verification_level"] == "precondition_rejected"
    assert result["action_dispatched"] is False
    assert result["retry_safe"] is False
    assert result["retryable"] is False
    assert result["recovery_action"] == "snapshot_and_inspect"
    assert "fresh snapshot" in result["recovery_hint"].lower()
    assert result["precondition"] == {"expected": "Delete", "actual": "Archive"}
    assert len([call for call in calls if "click" in call]) == 1


def test_a_bsk_click_that_fails_ambiguously_is_not_safe_to_retry():
    """A plain error let the model click again; the click may already have landed (double submit)."""
    from types import SimpleNamespace

    def fake_run(argv, **_kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="target not interactable")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    drv._snapshot_refs = {1: "ref-1"}
    drv._ref_labels = {1: "Pay now"}
    drv._ref_texts = {}
    res = drv.click(1)
    assert res.get("outcome") == "unknown", res
    assert res.get("retry_safe") is False
    assert "do not repeat" in (res.get("recovery_hint") or "").lower()

# Provider-selection regressions: never reuse refs across browser backends.
def test_browser_provider_stays_pinned_to_bsk_when_bridge_disappears(monkeypatch):
    """A BSK session must not silently fall back to Playwright and reuse its refs."""
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    class FakeBsk:
        def snapshot(self, limit=60):
            return {"status": "snapshot", "driver": "bsk", "count": 1}

    session = BrowserSession()
    monkeypatch.setattr(web, "SESSION", session)
    available = iter([FakeBsk(), None])
    monkeypatch.setattr(hark_tools, "_use_live_bsk", lambda _web: next(available))
    playwright_calls = []
    monkeypatch.setattr(session, "read", lambda limit=4000: playwright_calls.append("read") or {"status": "ok"})

    first = hark_tools.v3_browser({"action": "snapshot"})
    second = hark_tools.v3_browser({"action": "read"})

    assert first["driver"] == "bsk"
    assert "error" in second
    assert second.get("code") == "browser_provider_unavailable"
    assert playwright_calls == []


def test_browser_provider_stays_pinned_to_playwright_when_bsk_appears(monkeypatch):
    """A later BSK availability change must not move an existing Playwright context."""
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    class FakeBsk:
        def read(self, limit=4000):
            return {"status": "ok", "driver": "bsk"}

    session = BrowserSession()
    monkeypatch.setattr(web, "SESSION", session)
    available = iter([None, FakeBsk()])
    monkeypatch.setattr(hark_tools, "_use_live_bsk", lambda _web: next(available))
    monkeypatch.setattr(session, "snapshot", lambda limit=60: {"status": "snapshot", "driver": "playwright"})
    monkeypatch.setattr(session, "read", lambda limit=4000: {"status": "ok", "driver": "playwright"})

    first = hark_tools.v3_browser({"action": "snapshot"})
    second = hark_tools.v3_browser({"action": "read"})

    assert first["driver"] == "playwright"
    assert second["driver"] == "playwright"

def test_browser_open_is_explicit_recovery_from_unavailable_pinned_bsk(monkeypatch):
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession
    from hark.tools.bsk_driver import BSK_DRIVER

    class FakeBsk:
        def snapshot(self, limit=60):
            return {"status": "snapshot", "driver": "bsk"}

    session = BrowserSession()
    monkeypatch.setattr(web, "SESSION", session)
    available = iter([FakeBsk(), None])
    monkeypatch.setattr(hark_tools, "_use_live_bsk", lambda _web: next(available))
    invalidations = []
    monkeypatch.setattr(BSK_DRIVER, "invalidate_local_context", lambda: invalidations.append(True))
    monkeypatch.setattr(session, "open", lambda url: {"status": "opened", "url": url, "driver": "playwright"})

    first = hark_tools.v3_browser({"action": "snapshot"})
    recovered = hark_tools.v3_browser({"action": "open", "url": "https://example.com"})

    assert first["driver"] == "bsk"
    assert recovered["driver"] == "playwright"
    assert recovered["provider_reset"] == {
        "from": "bsk",
        "to": "playwright",
        "reason": "explicit_open_after_bsk_unavailable",
    }
    assert getattr(session, "_hark_browser_provider") == "playwright"
    assert invalidations == [True]


def test_browser_mutating_does_not_use_stale_bsk_labels_when_playwright_is_pinned(monkeypatch):
    from hark.llm import router
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession
    from hark.tools.bsk_driver import BSK_DRIVER

    class Router:
        def classify_browser_click(self, label, url):
            assert label == ""
            assert url == ""
            return True

    session = BrowserSession()
    setattr(session, "_hark_browser_provider", "playwright")
    monkeypatch.setattr(web, "SESSION", session)
    monkeypatch.setattr(session, "label_for_ref", lambda ref: "")
    monkeypatch.setattr(BSK_DRIVER, "label_for_ref", lambda ref: "Delete account")
    monkeypatch.setattr(type(BSK_DRIVER), "active_tab_url", property(lambda self: "https://bank.example"))
    monkeypatch.setattr(router, "SMART_ROUTER", Router())

    assert hark_tools._browser_mutating({"action": "click", "ref": 1}, {}) is True


def test_bsk_only_actions_do_not_switch_a_pinned_playwright_session(monkeypatch):
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    session = BrowserSession()
    setattr(session, "_hark_browser_provider", "playwright")
    monkeypatch.setattr(web, "SESSION", session)
    monkeypatch.setattr(
        hark_tools, "_use_live_bsk",
        lambda _web: (_ for _ in ()).throw(AssertionError("must not probe or switch to BSK")),
    )

    result = hark_tools.v3_browser({"action": "tabs"})

    assert result["code"] == "browser_provider_mismatch"
    assert getattr(session, "_hark_browser_provider") == "playwright"


def test_invalid_open_does_not_reset_unavailable_bsk_provider(monkeypatch):
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    class FakeBsk:
        def snapshot(self, limit=60):
            return {"status": "snapshot", "driver": "bsk"}

    session = BrowserSession()
    monkeypatch.setattr(web, "SESSION", session)
    monkeypatch.setattr(hark_tools, "_use_live_bsk", lambda _web: FakeBsk())
    first = hark_tools.v3_browser({"action": "snapshot"})
    invalid = hark_tools.v3_browser({"action": "open", "url": "file:///C:/Windows/win.ini"})

    assert first["driver"] == "bsk"
    assert "error" in invalid
    assert getattr(session, "_hark_browser_provider") == "bsk"


def test_bsk_provider_handoff_clears_all_local_session_and_snapshot_refs():
    driver = BskLiveDriver(binary="")
    driver._capture_session({"session_id": "old-session"})
    driver._active_tab_id = "old-tab"
    driver._active_tab_url = "https://stale.example"
    driver._ref_labels[7] = "Delete account"
    driver._ref_texts[7] = "stale text"
    driver._snapshot_refs.add(7)
    driver._snapshot_context_id = "old-context"
    driver._snapshot_observation_id = "old-observation"

    driver.invalidate_local_context()

    assert driver._session_id is None
    assert driver._active_tab_id is None
    assert driver.active_tab_url == ""
    assert driver.label_for_ref(7) == ""
    assert driver._ref_texts == {}
    assert driver._snapshot_refs == set()
    assert driver._snapshot_context_id == ""
    assert driver._snapshot_observation_id == ""
