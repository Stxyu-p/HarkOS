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
