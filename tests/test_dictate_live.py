"""Unit tests for Live Streaming STT helpers (dictate_live.py)."""

from __future__ import annotations

import asyncio
import io
import json
import struct
import wave

from hark.agent.dictate import DictateEngine
from hark.agent.dictate_live import (
    LiveTranscribeSession,
    build_live_setup,
    compute_pcm16_rms,
    extract_live_event,
    extract_live_transcription,
    pcm_to_wav_bytes,
)
from hark.llm.pool import KeyPool


def test_compute_pcm16_rms_handles_silence_and_signal():
    assert compute_pcm16_rms(b"") == 0.0
    assert compute_pcm16_rms(b"\x00\x00" * 160) == 0.0
    loud = struct.pack("<10h", *([8000, -8000] * 5))
    lvl = compute_pcm16_rms(loud)
    assert 0.5 < lvl <= 1.0


def test_pcm_to_wav_bytes_produces_valid_16khz_mono_riff():
    pcm = struct.pack("<100h", *([1200] * 100))
    wav_bytes = pcm_to_wav_bytes(pcm, sample_rate=16000)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.readframes(100) == pcm


def test_extract_live_transcription_parses_interim_and_confirmed_events():
    interim, confirmed, done = extract_live_transcription({
        "serverContent": {"interimInputTranscription": {"text": "Hello world"}}
    })
    assert interim == "Hello world" and confirmed == "" and done is False

    interim2, confirmed2, done2 = extract_live_transcription({
        "serverContent": {
            "inputTranscription": {"text": "Hello world."},
            "generationComplete": True,
        }
    })
    assert interim2 == "" and confirmed2 == "Hello world." and done2 is True


def test_extract_live_event_and_build_live_setup_for_translate_en():
    setup_tr = build_live_setup("gemini-4-live-translate", mode="translate_en", target_language="en")
    assert setup_tr["setup"]["model"] == "models/gemini-4-live-translate"
    assert setup_tr["setup"]["inputAudioTranscription"] == {}
    assert setup_tr["setup"]["outputAudioTranscription"] == {}
    gen_cfg = setup_tr["setup"]["generationConfig"]
    assert gen_cfg["responseModalities"] == ["TEXT"]
    assert gen_cfg["translationConfig"] == {"targetLanguageCode": "en", "echoTargetLanguage": True}

    setup_stt = build_live_setup("gemini-3.5-transcribe-live", mode="smart")
    assert setup_stt["setup"]["model"] == "models/gemini-3.5-transcribe-live"
    assert "translationConfig" not in setup_stt["setup"]["generationConfig"]

    ev = extract_live_event({
        "serverContent": {
            "inputTranscription": {"text": "สวัสดี"},
            "outputTranscription": {"text": "Hello"},
            "turnComplete": True,
        }
    })
    assert ev == {"interim": "", "confirmed": "สวัสดี", "translated": "Hello", "done": True}


def test_live_session_rotates_keys_and_falls_back_in_translate_mode(monkeypatch):
    pool = KeyPool(keys_loader=lambda: ["k1", "k2"])
    attempts: list[tuple[str, str]] = []
    model_changes: list[str] = []

    sess = LiveTranscribeSession(
        api_keys=["k1", "k2"],
        models=("gemini-4-live-translate", "gemini-3.5-live-translate-preview"),
        mode="translate_en",
        pool=pool,
        on_model_change=model_changes.append,
    )
    sess._captured_chunks = [b"\x01\x02" * 160]
    sess._stream_ended = True

    async def fake_run_single(ws_connect, model: str, key: str) -> bool:
        attempts.append((key, model))
        if key == "k1" and model == "gemini-4-live-translate":
            raise RuntimeError("HTTP 429 RESOURCE_EXHAUSTED")
        sess._source_parts.append("สวัสดีครับ")
        sess._translated_chunks.extend(["Hello", " there."])
        return True

    import websockets
    monkeypatch.setattr(sess, "_run_single_connection", fake_run_single)
    monkeypatch.setattr(websockets, "connect", lambda *a, **kw: None)
    asyncio.run(sess._ws_main())

    assert attempts == [
        ("k1", "gemini-4-live-translate"),
        ("k2", "gemini-4-live-translate"),
    ]
    assert sess.confirmed_text == "Hello there."
    assert sess.source_text == "สวัสดีครับ"
    assert pool.candidate_keys("gemini-4-live-translate", scope="dictate_translate") == ["k2"]


def test_process_text_skips_retranslation_when_already_translated(tmp_path):
    called: list[str] = []
    eng = DictateEngine(tmp_path, llm_fn=lambda sys_p, txt: called.append(txt) or "SHOULD_NOT_RUN")
    entry = eng.process_text(
        "Live translated output.",
        mode="translate_en",
        already_translated=True,
        source_text="คำพูดต้นฉบับ",
    )
    assert called == []
    assert entry["mode"] == "translate_en"
    assert entry["final_text"] == "Live translated output."
    assert entry["raw_text"] == "คำพูดต้นฉบับ"
