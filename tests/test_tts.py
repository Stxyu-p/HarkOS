"""Tests for hark_tts.py and read_aloud local TTS offload."""

from __future__ import annotations

import subprocess
import threading
import time


def test_tts_voice_selection_picks_thai_or_english(core):
    tts = core._tts()
    assert tts._pick_edge_voice("บทที่ 1 กาลครั้งหนึ่ง") == "th-TH-PremwadeeNeural"
    assert tts._pick_edge_voice("Chapter 1 Once upon a time") == "en-US-AriaNeural"
    assert tts._pick_edge_voice("hello", "custom-voice") == "custom-voice"


def test_the_chosen_tts_voice_reaches_the_speaker(home, core, monkeypatch):
    """tts_voice is a real setting: 'auto' means language pick, anything else is passed through."""
    tts = core._tts()
    heard: list[str] = []
    monkeypatch.setattr(tts.SPEAKER, "speak",
                        lambda text, **kw: (heard.append(kw.get("voice", "")),
                                            {"status": "speaking_local", "engine": "windows-sapi"})[1])
    root = home.path / "novels"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.txt").write_text("hello there", encoding="utf-8")

    for chosen, expected in (("auto", ""), ("en-US-GuyNeural", "en-US-GuyNeural")):
        monkeypatch.setattr(core, "load_settings", lambda c=chosen: {
            **core.DEFAULT_SETTINGS, "tts_voice": c, "project_root": str(root)})
        core.run_server_tool("read_aloud", {"source": "a.txt", "speak": "local"})
        assert heard[-1] == expected


def test_read_aloud_local_tts_offload_and_stop(home, core, monkeypatch):
    tts = core._tts()
    spoken: list[str] = []
    stopped: list[bool] = []

    monkeypatch.setattr(tts.SPEAKER, "speak", lambda text, **kw: (spoken.append(text), {"status": "speaking_local", "engine": "windows-sapi", "chars": len(text)})[1])
    monkeypatch.setattr(tts.SPEAKER, "stop", lambda: (stopped.append(True), {"status": "stopped"})[1])

    root = home.path / "novels"
    root.mkdir(parents=True, exist_ok=True)
    (root / "long.txt").write_text("นิยายยาวมาก " * 200, encoding="utf-8")
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True, "project_root": str(root)})

    # speak='local' offloads text to local TTS and does not return full text into Gemini Live TPM
    res = core.run_server_tool("read_aloud", {"source": "long.txt", "speak": "local"})
    assert res["status"] == "speaking_local"
    assert res["engine"] == "windows-sapi"
    assert "text" not in res
    assert len(spoken) == 1 and "นิยายยาวมาก" in spoken[0]

    # action='stop' halts local TTS immediately
    st = core.run_server_tool("read_aloud", {"action": "stop"})
    assert st["status"] == "stopped" and stopped == [True]


def test_read_aloud_local_reports_stopped_not_speaking(home, core, monkeypatch):
    """A speak() stopped mid-flight must not be reported as playing."""
    tts = core._tts()
    monkeypatch.setattr(tts.SPEAKER, "speak",
                        lambda text, **kw: {"status": "stopped", "engine": "edge-tts",
                                            "chars": len(text)})
    root = home.path / "novels"
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.txt").write_text("hello there " * 400, encoding="utf-8")
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True,
                                 "project_root": str(root)})

    res = core.run_server_tool("read_aloud", {"source": "a.txt", "speak": "local"})
    assert res["status"] == "stopped", res
    assert res["status"] != "speaking_local"

    # The resume/next path (second aload site) must behave the same way.
    res2 = core.run_server_tool("read_aloud", {"action": "next", "speak": "local"})
    assert res2["status"] == "stopped", res2


def test_empty_audio_is_reported_not_reported_as_speaking(core, monkeypatch):
    """edge-tts exits 0 but writes a 0-byte file: the silence must surface as an error."""
    tts = core._tts()
    monkeypatch.setattr(tts, "_detect_engine", lambda: "edge-tts")
    monkeypatch.setattr(tts, "_sapi_supports", lambda text: False)
    monkeypatch.setattr(tts.shutil, "which", lambda name: "/usr/bin/ffplay" if name == "ffplay" else None)

    def fake_run(cmd, **kw):
        target = cmd[cmd.index("--write-media") + 1]
        open(target, "wb").close()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(tts.subprocess, "run", fake_run)
    result = tts.SPEAKER.speak("hello there")
    assert "error" in result, result
    assert "edge-tts" in result["error"]
    assert tts.SPEAKER.status()["speaking"] is False


def test_edge_tts_retries_then_reports_success(core, monkeypatch):
    """A transient service drop must be retried, not reported as a dead engine."""
    tts = core._tts()
    monkeypatch.setattr(tts, "_detect_engine", lambda: "edge-tts")
    monkeypatch.setattr(tts.shutil, "which", lambda name: "/usr/bin/ffplay" if name == "ffplay" else None)
    monkeypatch.setattr(tts, "_play", lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""))

    calls = {"n": 0}

    def fake_run(cmd, **kw):
        calls["n"] += 1
        target = cmd[cmd.index("--write-media") + 1]
        if calls["n"] == 1:
            open(target, "wb").close()
            return subprocess.CompletedProcess(cmd, 1, "", "ConnectionClosedBeforeAudio close 1006")
        with open(target, "wb") as fh:
            fh.write(b"x" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(tts.subprocess, "run", fake_run)
    result = tts.SPEAKER.speak("hello there")
    assert result["status"] == "speaking_local", result
    assert calls["n"] == 2
    tts.SPEAKER.stop()


def test_a_test_run_never_plays_audio(core, monkeypatch):
    """A suite that speaks on every run is unusable; HARK_TTS_LIVE=1 opts back in."""
    tts = core._tts()
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_tts.py::x (call)")
    monkeypatch.delenv("HARK_TTS_LIVE", raising=False)

    proc = tts._play(["ffplay", "nope.mp3"])

    assert tts._muted() is True
    assert proc.poll() == 0, "a muted player reports itself finished instead of opening a device"

    monkeypatch.setenv("HARK_TTS_LIVE", "1")
    assert tts._muted() is False


def _slow_speaker(core, monkeypatch):
    """LocalSpeaker whose edge synthesis blocks on an event; play is recorded."""
    tts = core._tts()
    speaker = tts.LocalSpeaker()
    monkeypatch.setattr(tts, "_detect_engine", lambda: "edge-tts")
    monkeypatch.setattr(tts, "_sapi_supports", lambda text: False)
    monkeypatch.setattr(tts.shutil, "which",
                        lambda name: "ffplay" if name == "ffplay" else None)
    started = threading.Event()
    release = threading.Event()
    played: list[list[str]] = []

    def slow_synth(voice, txt_file, mp3, *, attempts=None, timeout=None):
        started.set()
        release.wait(timeout=10)
        return True, ""

    def fake_play(cmd):
        played.append(cmd)
        return tts._MutedProc()

    monkeypatch.setattr(tts, "_edge_tts_to_file", slow_synth)
    monkeypatch.setattr(tts, "_play", fake_play)
    return tts, speaker, started, release, played


def test_stop_returns_while_synthesis_is_running(core, monkeypatch):
    """stop() must not wait for edge-tts synthesis (up to 3x45s) to finish."""
    tts, speaker, started, release, played = _slow_speaker(core, monkeypatch)
    result: list[dict] = []
    thread = threading.Thread(
        target=lambda: result.append(speaker.speak("hello there")), daemon=True)
    thread.start()
    try:
        assert started.wait(timeout=5), "synthesis never started"
        t0 = time.monotonic()
        stopped = speaker.stop()
        assert time.monotonic() - t0 < 1.0, "stop() blocked on synthesis"
        assert stopped["status"] == "stopped"
    finally:
        release.set()
        thread.join(timeout=5)
    assert not thread.is_alive(), "speak() never returned after synthesis ended"
    assert result and result[0]["status"] == "stopped", result


def test_synthesis_stopped_midway_never_starts_playback(core, monkeypatch):
    """A synthesis finished after stop() must be discarded, not played."""
    tts, speaker, started, release, played = _slow_speaker(core, monkeypatch)
    result: list[dict] = []
    thread = threading.Thread(
        target=lambda: result.append(speaker.speak("hello there")), daemon=True)
    thread.start()
    try:
        assert started.wait(timeout=5), "synthesis never started"
        speaker.stop()
    finally:
        release.set()
        thread.join(timeout=5)
    assert not thread.is_alive(), "speak() never returned after synthesis ended"
    assert result and result[0]["status"] == "stopped", result
    assert played == [], f"stopped synthesis started playback: {played}"
    assert speaker.status()["speaking"] is False
