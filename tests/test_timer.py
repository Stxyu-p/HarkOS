"""Timer reminders must speak the label, survive a restart, and report honestly."""

from __future__ import annotations

import json
import time


def test_notify_timer_speaks_the_label(core, monkeypatch):
    tts = core._tts()
    said: list[str] = []
    monkeypatch.setattr(tts.SPEAKER, "speak",
                        lambda text, **kw: (said.append(text), {"status": "speaking_local", "engine": "edge-tts"})[1])
    from hark_tools import _notify_timer

    res = _notify_timer("ชงกาแฟ", 60)
    assert said and "ชงกาแฟ" in said[0]
    assert res["engine"] == "edge-tts" and "speech_error" not in res


def test_notify_timer_reports_speech_failure(core, monkeypatch):
    tts = core._tts()
    monkeypatch.setattr(tts.SPEAKER, "speak", lambda text, **kw: {"error": "edge-tts: close 1006"})
    from hark_tools import _notify_timer

    res = _notify_timer("ยา", 30)
    assert "close 1006" in res["speech_error"]


def test_timer_persists_and_restores(tmp_path, monkeypatch):
    import hark_tools as ht

    monkeypatch.setattr(ht, "_TIMER_FILE", tmp_path / "timers.json")
    monkeypatch.setattr(ht, "_TIMERS", {})
    ht._TIMERS.clear()

    out = ht.set_timer({"seconds": 120, "label": "ยาพี่โชค"})
    saved = json.loads((tmp_path / "timers.json").read_text(encoding="utf-8"))
    assert saved[0]["id"] == out["id"] and saved[0]["label"] == "ยาพี่โชค"

    ht._TIMERS.clear()
    assert ht._restore_timers() == {"restored": 1, "missed": 0}
    assert ht.set_timer({"action": "list"})["timers"][0]["seconds_left"] > 100

    ht.set_timer({"action": "cancel", "timer_id": out["id"]})
    assert json.loads((tmp_path / "timers.json").read_text(encoding="utf-8")) == []


def test_timer_missed_while_down_is_announced(tmp_path, monkeypatch):
    import hark_tools as ht

    monkeypatch.setattr(ht, "_TIMER_FILE", tmp_path / "timers.json")
    monkeypatch.setattr(ht, "_TIMERS", {})
    monkeypatch.setattr(ht, "_notify_timer", lambda label, seconds=0: {"label": label})
    (tmp_path / "timers.json").write_text(
        json.dumps([{"id": "t-late", "label": "missed", "ends_at": time.time() - 60}]), encoding="utf-8")

    assert ht._restore_timers() == {"restored": 0, "missed": 1}
