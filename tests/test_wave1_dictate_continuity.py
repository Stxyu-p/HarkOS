"""Wave 1 Task 7 tests: Voice-Dictate auto duck/resume, real mic RMS waveform & shared context."""

import pathlib
import struct
from hark.agent.dictate_live import pcm16_rms

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_pcm16_rms_silence_and_loud_signal():
    silence = b"\x00\x00" * 160
    assert pcm16_rms(silence) == 0.0
    loud = struct.pack("<160h", *([16000] * 160))
    val = pcm16_rms(loud)
    assert 0.45 <= val <= 1.0


def test_frontend_dictate_uses_real_rms_and_unmutes_on_done_or_error():
    main_js = (ROOT / "src/standalone/js/main.js").read_text(encoding="utf-8")
    dict_js = (ROOT / "src/standalone/js/views/dictate.js").read_text(encoding="utf-8")
    api_py = (ROOT / "hark_api.py").read_text(encoding="utf-8") + (ROOT / "hark/api/dictate.py").read_text(encoding="utf-8")
    assert "liveAutoDuckedByDictate" in main_js
    # Review Focus #5: must restore live mic on BOTH done and error, plus non-SSE recorder failure / browser fallback
    assert "ev.step === 'done' || ev.step === 'error'" in main_js
    assert "restoreLiveMicAfterDictate" in main_js
    assert "restoreLiveMicAfterDictate" in dict_js
    assert 'PROGRESS_BUS.emit("dictate", "error"' in api_py
    assert "state.dictate.rms" in dict_js
    assert "Math.sin(t + i * 0.55)" not in dict_js
