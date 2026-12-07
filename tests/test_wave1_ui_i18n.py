"""Wave 1 Task 8 tests: unified compact floating approval mini-pill across all views & TH/EN i18n."""

import pathlib
import subprocess
import hark_core


def test_ui_language_setting_supported():
    assert "ui_language" in hark_core.DEFAULT_SETTINGS
    assert hark_core.DEFAULT_SETTINGS["ui_language"] in ("th", "en")
    assert hark_core._ENUM_SETTINGS.get("ui_language") == ("th", "en")


def test_approval_pill_unified_and_i18n_modules_valid():
    html = pathlib.Path("src/standalone/index.html").read_text(encoding="utf-8")
    assert 'id="approvalMiniPill"' in html
    assert 'id="langToggleBtn"' in html
    assert 'id="studioApproval"' not in html
    for js in (
        "src/standalone/js/i18n.js",
        "src/standalone/js/approval_pill.js",
        "src/standalone/js/main.js",
        "src/standalone/js/chrome.js",
        "src/standalone/js/views/studio.js",
    ):
        proc = subprocess.run(["node", "--check", js], capture_output=True, text=True)
        assert proc.returncode == 0, f"{js}: {proc.stderr}"
    i18n_src = pathlib.Path("src/standalone/js/i18n.js").read_text(encoding="utf-8")
    for required_key in ("approve_confirm", "approve_scope", "approve_deny", "tier4_click_only"):
        assert required_key in i18n_src
