"""Unit tests for Live Streaming STT helpers (dictate_live.py)."""

from __future__ import annotations

import io
import struct
import wave

from hark.agent.dictate_live import (
    compute_pcm16_rms,
    extract_live_transcription,
    pcm_to_wav_bytes,
)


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
