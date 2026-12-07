"""Wave 2 Task 4 tests: Watch & Learn v1 semantic capture, URL redaction & deterministic compilation."""

from __future__ import annotations

from pathlib import Path
import time

from hark.forge.store import ForgeStore
from hark.forge.watcher import WatchLearner, scrub_watch_url


def test_scrub_watch_url_strips_fragments_credentials_and_tokens():
    dirty = "https://alice:hunter2@app.example.com:8443/dash?tab=main&access_token=SECRET&code=123&state=xyz#access_token=LEAK"
    clean = scrub_watch_url(dirty)
    assert clean == "https://app.example.com:8443/dash?tab=main"
    assert "hunter2" not in clean
    assert "SECRET" not in clean
    assert "LEAK" not in clean
    assert scrub_watch_url("javascript:alert(1)") == ""
    assert scrub_watch_url("file:///C:/Users/me/.env") == ""


def test_watch_learner_captures_only_when_browser_focused_and_compiles_routine(tmp_path: Path):
    store = ForgeStore(base_dir=tmp_path / "forge")
    tab_calls = {"n": 0}
    sequence = [
        {"process": "Code.exe", "title": "hark - Visual Studio Code"},
        {"process": "Code.exe", "title": "hark - Visual Studio Code"},  # duplicate -> deduped
        {"process": "chrome.exe", "title": "GitHub - Pull Requests"},
        {"process": "Spotify.exe", "title": "Lo-fi Beats"},
    ]
    idx = {"i": 0}

    def fake_win():
        i = min(idx["i"], len(sequence) - 1)
        idx["i"] += 1
        return sequence[i]

    def fake_tab():
        tab_calls["n"] += 1
        return "https://github.com/Stxyu-p/hark?token=SECRET#fragment_leak"

    wl = WatchLearner(window_probe=fake_win, tab_probe=fake_tab, poll_interval_s=0.05, max_duration_s=5.0)
    started = wl.start(name="Morning Coding", trigger="เริ่มโค้ดเช้านี้", store=store)
    assert started["status"] == "watching"
    time.sleep(0.32)
    stopped = wl.stop()
    assert stopped["ok"] is True
    assert stopped["status"] == "saved"
    # tab_probe must ONLY run on the chrome.exe tick, NOT on Code.exe / Spotify.exe
    assert tab_calls["n"] == 1
    steps = stopped["item"]["spec"]["steps"]
    assert steps == [
        {"tool": "act", "args": {"action": "open", "kind": "app", "target": "vscode"}},
        {"tool": "browser", "args": {"action": "open", "url": "https://github.com/Stxyu-p/hark"}},
        {"tool": "act", "args": {"action": "open", "kind": "app", "target": "spotify"}},
    ]
    assert store.get_item("morning_coding") is not None


def test_default_window_probe_imports_real_desktop_active_window():
    from hark.forge.watcher import _default_window_probe
    from hark.tools.desktop import active_window

    info = active_window()
    assert isinstance(info, dict) and "process" in info and "title" in info
    probed = _default_window_probe()
    assert isinstance(probed, dict) and "process" in probed and "title" in probed
