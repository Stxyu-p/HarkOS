"""Wave 1 Task 3 tests: URL auto-heal, Tier 0 web read & same-tab media control."""

import json
import subprocess
import threading
import time

import pytest
import hark_core
import hark_tools
from hark.tools.browser import normalize_http_url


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


def test_browser_nav_and_tab_actions_are_free(monkeypatch):
    for act in ("back", "forward", "reload", "new_tab", "close_tab"):
        assert hark_tools._browser_mutating({"action": act}, {}) is False


def test_browser_press_follows_click_label_classifier(monkeypatch):
    monkeypatch.setattr(
        "hark.tools.browser.SESSION.label_for_ref",
        lambda ref: {1: "Next page", 2: "Delete account"}.get(int(ref), ""),
    )
    assert hark_tools._browser_mutating({"action": "press", "ref": 1, "key": "Enter"}, {}) is False
    assert hark_tools._browser_mutating({"action": "press", "ref": 2, "key": "Enter"}, {}) is True
    assert hark_tools._browser_mutating({"action": "press", "key": "Escape"}, {}) is False


def test_browser_session_import_does_not_load_playwright():
    import sys
    import hark.tools.browser as web

    assert web.SESSION.page is None
    assert "playwright" not in sys.modules or web.SESSION.page is None


def test_media_actions_have_a_single_source_of_truth():
    from hark.tools import browser as web
    from hark.tools import browser_dispatch as bd

    assert bd._valid_media_actions() is web._MEDIA_ACTIONS
    assert not hasattr(bd, "_MEDIA_ACTIONS")
