"""Tests for hark_tts.py and read_aloud local TTS offload."""

from __future__ import annotations


def test_tts_voice_selection_picks_thai_or_english(core):
    tts = core._tts()
    assert tts._pick_edge_voice("บทที่ 1 กาลครั้งหนึ่ง") == "th-TH-PremwadeeNeural"
    assert tts._pick_edge_voice("Chapter 1 Once upon a time") == "en-US-AriaNeural"
    assert tts._pick_edge_voice("hello", "custom-voice") == "custom-voice"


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
