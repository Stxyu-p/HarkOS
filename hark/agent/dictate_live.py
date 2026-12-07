"""Real-time Streaming Speech-to-Text via Gemini Live API (``gemini-3.5-transcribe-live``).

Streams 16 kHz 16-bit mono PCM audio chunks from Windows ``winmm.waveInOpen``
directly over ``BidiGenerateContent`` WebSocket so interim & confirmed words
appear on the Floating Dictate HUD while the user is still speaking.

Keeps all raw PCM chunks in memory so if the live WebSocket disconnects or yields
nothing, the caller can seamlessly fall back to batch ``dictate_from_wav``.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
from ctypes import wintypes
import io
import json
import math
import os
import queue
import struct
import threading
import time
from typing import Any, Callable, Optional
import wave

_WS_ENDPOINT = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)

_WAVE_MAPPER = 0xFFFFFFFF
_WAVE_FORMAT_PCM = 1
_CALLBACK_EVENT = 0x00050000
_WHDR_DONE = 0x00000001
_SAMPLE_RATE = 16000
_CHANNELS = 1
_BITS_PER_SAMPLE = 16
_CHUNK_FRAMES = 1600  # 100ms per buffer (3200 bytes)
_NUM_BUFFERS = 6


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_char_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_void_p),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_void_p),
    ]


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Return normalized RMS amplitude (0.0..1.0) for 16-bit signed little-endian PCM."""
    n_samples = len(pcm_bytes) // 2
    if n_samples <= 0:
        return 0.0
    samples = struct.unpack(f"<{n_samples}h", pcm_bytes[: n_samples * 2])
    mean_sq = sum(s * s for s in samples) / n_samples
    rms = math.sqrt(mean_sq) / 32768.0
    # Boost conversational speech levels into a lively 0..1 range for the HUD meter.
    return max(0.0, min(1.0, rms * 4.5))


def pcm_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = _SAMPLE_RATE) -> bytes:
    """Wrap raw 16-bit mono PCM bytes into a valid RIFF WAV payload."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(_CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def extract_live_transcription(msg: dict[str, Any]) -> tuple[str, str, bool]:
    """Parse (interim_text, confirmed_text, turn_complete) from a BidiGenerateContent JSON message."""
    sc = msg.get("serverContent")
    if not isinstance(sc, dict):
        return "", "", False
    interim = ""
    confirmed = ""
    raw_interim = sc.get("interimInputTranscription")
    if isinstance(raw_interim, dict):
        interim = str(raw_interim.get("text") or "")
    raw_confirmed = sc.get("inputTranscription")
    if isinstance(raw_confirmed, dict):
        confirmed = str(raw_confirmed.get("text") or "")
    done = bool(sc.get("generationComplete") or sc.get("turnComplete"))
    return interim, confirmed, done


class WaveInPCMRecorder:
    """Zero-dependency Windows PCM 16kHz mono mic streamer via winmm.waveInOpen."""

    def __init__(
        self,
        *,
        on_chunk: Optional[Callable[[bytes, float], None]] = None,
    ) -> None:
        self._on_chunk = on_chunk
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._recording = False
        self._started_at = 0.0
        self._pcm_chunks: list[bytes] = []
        self._lock = threading.Lock()
        self._start_err: Optional[Exception] = None
        self._ready_ev = threading.Event()

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start(self) -> None:
        if os.name != "nt":
            raise RuntimeError("WaveInPCMRecorder requires Windows")
        if self._recording:
            return
        self._stop_ev.clear()
        self._ready_ev.clear()
        self._start_err = None
        with self._lock:
            self._pcm_chunks.clear()
        self._started_at = time.monotonic()
        self._thread = threading.Thread(target=self._capture_loop, name="hark-wavein-pcm", daemon=True)
        self._thread.start()
        self._ready_ev.wait(timeout=3.0)
        if self._start_err is not None:
            raise self._start_err
        if not self._recording:
            raise RuntimeError("WaveIn mic initialization timed out")

    def stop(self) -> tuple[bytes, int]:
        if not self._recording:
            return b"", 0
        dur_ms = int((time.monotonic() - self._started_at) * 1000)
        self._stop_ev.set()
        if self._thread is not None:
            self._thread.join(timeout=2.5)
        self._recording = False
        with self._lock:
            pcm = b"".join(self._pcm_chunks)
        return pcm, dur_ms

    def cancel(self) -> None:
        self._stop_ev.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        self._recording = False
        with self._lock:
            self._pcm_chunks.clear()

    def _capture_loop(self) -> None:
        winmm = ctypes.windll.winmm
        kernel32 = ctypes.windll.kernel32
        hwi = wintypes.HANDLE()
        event_handle = kernel32.CreateEventW(None, False, False, None)
        if not event_handle:
            self._start_err = RuntimeError("CreateEventW failed")
            self._ready_ev.set()
            return

        wfx = _WAVEFORMATEX(
            wFormatTag=_WAVE_FORMAT_PCM,
            nChannels=_CHANNELS,
            nSamplesPerSec=_SAMPLE_RATE,
            nAvgBytesPerSec=_SAMPLE_RATE * _CHANNELS * (_BITS_PER_SAMPLE // 8),
            nBlockAlign=_CHANNELS * (_BITS_PER_SAMPLE // 8),
            wBitsPerSample=_BITS_PER_SAMPLE,
            cbSize=0,
        )
        rc = int(winmm.waveInOpen(
            ctypes.byref(hwi),
            _WAVE_MAPPER,
            ctypes.byref(wfx),
            event_handle,
            0,
            _CALLBACK_EVENT,
        ))
        if rc != 0:
            kernel32.CloseHandle(event_handle)
            self._start_err = RuntimeError(f"waveInOpen failed (rc={rc})")
            self._ready_ev.set()
            return

        buf_bytes = _CHUNK_FRAMES * 2
        raw_buffers = [ctypes.create_string_buffer(buf_bytes) for _ in range(_NUM_BUFFERS)]
        headers = [_WAVEHDR() for _ in range(_NUM_BUFFERS)]
        hdr_size = ctypes.sizeof(_WAVEHDR)
        try:
            for idx, (rb, hdr) in enumerate(zip(raw_buffers, headers)):
                hdr.lpData = ctypes.cast(rb, ctypes.c_char_p)
                hdr.dwBufferLength = buf_bytes
                hdr.dwUser = idx
                winmm.waveInPrepareHeader(hwi, ctypes.byref(hdr), hdr_size)
                winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), hdr_size)

            rc = int(winmm.waveInStart(hwi))
            if rc != 0:
                self._start_err = RuntimeError(f"waveInStart failed (rc={rc})")
                self._ready_ev.set()
                return

            self._recording = True
            self._ready_ev.set()

            while not self._stop_ev.is_set():
                kernel32.WaitForSingleObject(event_handle, 80)
                for rb, hdr in zip(raw_buffers, headers):
                    if hdr.dwFlags & _WHDR_DONE:
                        recorded = int(hdr.dwBytesRecorded)
                        if recorded > 0:
                            chunk = rb.raw[:recorded]
                            with self._lock:
                                self._pcm_chunks.append(chunk)
                            if self._on_chunk is not None:
                                try:
                                    self._on_chunk(chunk, compute_pcm16_rms(chunk))
                                except Exception:
                                    pass
                        if not self._stop_ev.is_set():
                            hdr.dwBytesRecorded = 0
                            winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), hdr_size)
        finally:
            try:
                winmm.waveInStop(hwi)
                winmm.waveInReset(hwi)
                for rb, hdr in zip(raw_buffers, headers):
                    if hdr.dwFlags & _WHDR_DONE and hdr.dwBytesRecorded > 0:
                        chunk = rb.raw[: int(hdr.dwBytesRecorded)]
                        with self._lock:
                            self._pcm_chunks.append(chunk)
                    winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdr), hdr_size)
            except Exception:
                pass
            try:
                winmm.waveInClose(hwi)
            except Exception:
                pass
            kernel32.CloseHandle(event_handle)


class LiveTranscribeSession:
    """Streams mic PCM to ``gemini-3.5-transcribe-live`` and emits live interim/confirmed text."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.5-transcribe-live",
        on_update: Optional[Callable[[str, str, float], None]] = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self._on_update = on_update
        self._chunk_q: queue.Queue[Optional[bytes]] = queue.Queue()
        self._confirmed_parts: list[str] = []
        self._interim = ""
        self._level = 0.0
        self._ws_error = ""
        self._done_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._recorder = WaveInPCMRecorder(on_chunk=self._handle_mic_chunk)

    @property
    def is_recording(self) -> bool:
        return self._recorder.is_recording

    def _handle_mic_chunk(self, chunk: bytes, level: float) -> None:
        self._level = level
        self._chunk_q.put(chunk)
        if self._on_update is not None:
            self._on_update(self.confirmed_text, self._interim, level)

    @property
    def confirmed_text(self) -> str:
        return " ".join(p for p in self._confirmed_parts if p).strip()

    def start(self) -> None:
        self._recorder.start()
        self._thread = threading.Thread(target=self._run_ws_thread, name="hark-live-stt", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.5) -> dict[str, Any]:
        pcm_bytes, dur_ms = self._recorder.stop()
        self._chunk_q.put(None)  # signal audioStreamEnd
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        full = " ".join(p for p in (*self._confirmed_parts, self._interim) if p).strip()
        return {
            "text": full,
            "pcm_bytes": pcm_bytes,
            "duration_ms": dur_ms,
            "model": self.model,
            "ws_error": self._ws_error,
        }

    def cancel(self) -> None:
        self._recorder.cancel()
        self._chunk_q.put(None)

    def _run_ws_thread(self) -> None:
        try:
            asyncio.run(self._ws_main())
        except Exception as exc:
            self._ws_error = str(exc)
        finally:
            self._done_ev.set()

    async def _ws_main(self) -> None:
        import websockets

        url = f"{_WS_ENDPOINT}?key={self.api_key}"
        async with websockets.connect(url, open_timeout=8.0, close_timeout=2.0) as ws:
            setup = {
                "setup": {
                    "model": f"models/{self.model}",
                    "generationConfig": {"responseModalities": ["TEXT"]},
                }
            }
            await ws.send(json.dumps(setup))
            await asyncio.wait_for(ws.recv(), timeout=8.0)

            async def _sender() -> None:
                while True:
                    chunk = await asyncio.to_thread(self._chunk_q.get)
                    if chunk is None:
                        await ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
                        return
                    payload = {
                        "realtimeInput": {
                            "audio": {
                                "mimeType": "audio/pcm;rate=16000",
                                "data": base64.b64encode(chunk).decode("ascii"),
                            }
                        }
                    }
                    await ws.send(json.dumps(payload))

            async def _receiver() -> None:
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                    except asyncio.TimeoutError:
                        if self._done_ev.is_set():
                            return
                        continue
                    try:
                        msg = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(msg, dict):
                        continue
                    interim, confirmed, done = extract_live_transcription(msg)
                    changed = False
                    if confirmed:
                        # Replace trailing interim with confirmed utterance.
                        self._confirmed_parts.append(confirmed.strip())
                        self._interim = ""
                        changed = True
                    elif interim:
                        self._interim = interim.strip()
                        changed = True
                    if changed and self._on_update is not None:
                        self._on_update(self.confirmed_text, self._interim, self._level)
                    if done and self._chunk_q.empty():
                        return

            sender_task = asyncio.create_task(_sender())
            receiver_task = asyncio.create_task(_receiver())
            await sender_task
            self._done_ev.set()
            try:
                await asyncio.wait_for(receiver_task, timeout=2.2)
            except asyncio.TimeoutError:
                receiver_task.cancel()


__all__ = [
    "LiveTranscribeSession",
    "WaveInPCMRecorder",
    "compute_pcm16_rms",
    "extract_live_transcription",
    "pcm_to_wav_bytes",
]
