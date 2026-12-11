"""Wave 1 Task 8 tests: unified compact floating approval mini-pill across all views & TH/EN i18n."""

import pathlib
import subprocess
import hark_core

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_ui_language_setting_supported():
    assert "ui_language" in hark_core.DEFAULT_SETTINGS
    assert hark_core.DEFAULT_SETTINGS["ui_language"] in ("th", "en")
    assert hark_core._ENUM_SETTINGS.get("ui_language") == ("th", "en")


def test_approval_pill_unified_and_i18n_modules_valid():
    html = (ROOT / "src/standalone/index.html").read_text(encoding="utf-8")
    assert 'id="approvalMiniPill"' in html
    assert 'id="langToggleBtn"' in html
    assert 'id="studioApproval"' not in html
    for rel in (
        "src/standalone/js/i18n.js",
        "src/standalone/js/approval_pill.js",
        "src/standalone/js/main.js",
        "src/standalone/js/chrome.js",
        "src/standalone/js/views/studio.js",
        "src/standalone/js/views/activity.js",
        "src/standalone/js/views/dictate.js",
    ):
        proc = subprocess.run(["node", "--check", str(ROOT / rel)], capture_output=True, text=True)
        assert proc.returncode == 0, f"{rel}: {proc.stderr}"
    i18n_src = (ROOT / "src/standalone/js/i18n.js").read_text(encoding="utf-8")
    for required_key in ("approve_confirm", "approve_scope", "approve_deny", "mutating_click_only"):
        assert required_key in i18n_src
    # Critical #2 + Important #1/#3/#7 contracts
    main_js = (ROOT / "src/standalone/js/main.js").read_text(encoding="utf-8")
    pill_js = (ROOT / "src/standalone/js/approval_pill.js").read_text(encoding="utf-8")
    act_js = (ROOT / "src/standalone/js/views/activity.js").read_text(encoding="utf-8")
    tools_js = (ROOT / "src/engine/03_tools.js").read_text(encoding="utf-8")
    audio_js = (ROOT / "src/engine/05_audio_store.js").read_text(encoding="utf-8")
    assert "isProgressEvent" in main_js and "checkVoiceQueueApproval" in main_js
    assert "answerEdit(act === 'confirm' ? 'approve' : 'deny'" in pill_js
    assert "answerEdit('approve', 'ui_click')" in act_js
    # Evolution must be honest when its fetch fails: an unreachable API must
    # never render as "Smooth sailing" (zero incidents) because .catch()
    # swallowed the failure and left empty state behind.
    assert "state._evoError" in act_js
    assert "Could not load evolution data" in act_js
    assert "Smooth sailing" in act_js
    assert "env.rpc" not in tools_js and "env.onEvent" not in tools_js
    assert "devicechange" in audio_js
