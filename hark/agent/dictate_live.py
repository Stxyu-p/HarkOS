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
from typing import Any, Callable, Optional, Sequence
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


def _configure_win32_wavein_apis(winmm: Any, kernel32: Any) -> None:
    """Declare pointer-sized HANDLE/DWORD_PTR prototypes for Win64 ABI safety."""
    kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    lp_wavehdr = ctypes.POINTER(_WAVEHDR)
    winmm.waveInOpen.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.UINT,
        ctypes.POINTER(_WAVEFORMATEX),
        ctypes.c_size_t,
        ctypes.c_size_t,
        wintypes.DWORD,
    ]
    winmm.waveInOpen.restype = wintypes.UINT
    for fn_name in ("waveInPrepareHeader", "waveInAddBuffer", "waveInUnprepareHeader"):
        fn = getattr(winmm, fn_name)
        fn.argtypes = [wintypes.HANDLE, lp_wavehdr, wintypes.UINT]
        fn.restype = wintypes.UINT
    for fn_name in ("waveInStart", "waveInStop", "waveInReset", "waveInClose"):
        fn = getattr(winmm, fn_name)
        fn.argtypes = [wintypes.HANDLE]
        fn.restype = wintypes.UINT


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


pcm16_rms = compute_pcm16_rms


def pcm_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = _SAMPLE_RATE) -> bytes:
    """Wrap raw 16-bit mono PCM bytes into a valid RIFF WAV payload."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(_CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def extract_live_event(msg: dict[str, Any]) -> dict[str, Any]:
    """Parse live STT / Live Translate fields from a BidiGenerateContent JSON message."""
    sc = msg.get("serverContent")
    if not isinstance(sc, dict):
        return {"interim": "", "confirmed": "", "translated": "", "done": False}
    interim = ""
    confirmed = ""
    translated = ""
    raw_interim = sc.get("interimInputTranscription")
    if isinstance(raw_interim, dict):
        interim = str(raw_interim.get("text") or "")
    raw_confirmed = sc.get("inputTranscription")
    if isinstance(raw_confirmed, dict):
        confirmed = str(raw_confirmed.get("text") or "")
    raw_output = sc.get("outputTranscription")
    if isinstance(raw_output, dict):
        translated = str(raw_output.get("text") or "")
    elif isinstance(sc.get("modelTurn"), dict):
        parts = sc["modelTurn"].get("parts") or []
        txt_parts = [str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")]
        if txt_parts:
            translated = "".join(txt_parts)
    done = bool(sc.get("generationComplete") or sc.get("turnComplete"))
    return {"interim": interim, "confirmed": confirmed, "translated": translated, "done": done}


def extract_live_transcription(msg: dict[str, Any]) -> tuple[str, str, bool]:
    """Parse (interim_text, confirmed_text, turn_complete) from a BidiGenerateContent JSON message."""
    ev = extract_live_event(msg)
    return ev["interim"], ev["confirmed"], ev["done"]


def build_live_setup(model: str, *, mode: str = "smart", target_language: str = "en") -> dict[str, Any]:
    """Build BidiGenerateContent setup payload for streaming STT or Live Translate."""
    mid = str(model or "gemini-3.5-transcribe-live").strip().removeprefix("models/")
    is_translate = (str(mode or "").strip().lower() == "translate_en") or ("translate" in mid.lower())
    if is_translate:
        return {
            "setup": {
                "model": f"models/{mid}",
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "generationConfig": {
                    "responseModalities": ["TEXT"],
                    "translationConfig": {
                        "targetLanguageCode": str(target_language or "en").strip() or "en",
                        "echoTargetLanguage": True,
                    },
                },
            }
        }
    return {
        "setup": {
            "model": f"models/{mid}",
            "generationConfig": {"responseModalities": ["TEXT"]},
        }
    }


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
        _configure_win32_wavein_apis(winmm, kernel32)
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
        cb_ptr = ctypes.c_size_t(int(getattr(event_handle, "value", event_handle) or 0)).value
        rc = int(winmm.waveInOpen(
            ctypes.byref(hwi),
            _WAVE_MAPPER,
            ctypes.byref(wfx),
            cb_ptr,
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


def _extract_ws_status(exc: BaseException) -> Optional[int]:
    """Best-effort HTTP status extraction from websockets or transport exceptions."""
    for candidate in (getattr(exc, "status_code", None), getattr(getattr(exc, "response", None), "status_code", None)):
        if candidate is not None:
            try:
                return int(candidate)
            except (TypeError, ValueError):
                pass
    msg = str(exc)
    for code in (429, 401, 403, 404, 500, 502, 503, 504):
        if str(code) in msg:
            return code
    return None


class LiveTranscribeSession:
    """Streams mic PCM to Gemini Live STT or Live Translate with key-pool & model rotation."""

    def __init__(
        self,
        *,
        api_key: str = "",
        api_keys: Optional[Sequence[str]] = None,
        model: str = "gemini-3.5-transcribe-live",
        models: Optional[Sequence[str]] = None,
        mode: str = "smart",
        target_language: str = "en",
        pool: Any = None,
        on_update: Optional[Callable[[str, str, float], None]] = None,
        on_model_change: Optional[Callable[[str], None]] = None,
    ) -> None:
        raw_keys = [*(api_keys or ()), *([api_key] if api_key else [])]
        self._keys: list[str] = list(dict.fromkeys(str(k).strip() for k in raw_keys if str(k).strip()))
        self.api_key = self._keys[0] if self._keys else ""
        raw_models = [str(m).strip() for m in (models or (model,)) if str(m).strip()]
        self._models: tuple[str, ...] = tuple(dict.fromkeys(raw_models or ["gemini-3.5-transcribe-live"]))
        self.model = self._models[0]
        self.mode = str(mode or "smart").strip().lower()
        self.target_language = str(target_language or "en").strip() or "en"
        self.translate_mode = (self.mode == "translate_en") or ("translate" in self.model.lower())
        self._pool = pool
        self._on_update = on_update
        self._on_model_change = on_model_change

        self._buf_lock = threading.Lock()
        self._captured_chunks: list[bytes] = []
        self._stream_ended = False
        self._wake_ev = threading.Event()
        self._confirmed_parts: list[str] = []
        self._source_parts: list[str] = []
        self._translated_chunks: list[str] = []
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
        with self._buf_lock:
            self._captured_chunks.append(chunk)
        self._wake_ev.set()
        if self._on_update is not None:
            self._on_update(self.confirmed_text, self._interim, level)

    def _wait_for_chunk_or_end(self, cursor: int) -> tuple[list[bytes], bool]:
        while True:
            with self._buf_lock:
                if cursor < len(self._captured_chunks):
                    return list(self._captured_chunks[cursor:]), False
                if self._stream_ended:
                    return [], True
            self._wake_ev.wait(timeout=0.05)
            self._wake_ev.clear()

    def _has_pending_audio(self, cursor: int) -> bool:
        with self._buf_lock:
            return cursor < len(self._captured_chunks)

    @property
    def confirmed_text(self) -> str:
        if self.translate_mode and self._translated_chunks:
            return "".join(self._translated_chunks).strip()
        return " ".join(p for p in self._confirmed_parts if p).strip()

    @property
    def source_text(self) -> str:
        return "".join(self._source_parts).strip()

    def start(self) -> None:
        self._recorder.start()
        self._thread = threading.Thread(target=self._run_ws_thread, name="hark-live-stt", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.5) -> dict[str, Any]:
        pcm_bytes, dur_ms = self._recorder.stop()
        with self._buf_lock:
            self._stream_ended = True
        self._wake_ev.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        if self.translate_mode:
            full = self.confirmed_text
        else:
            full = " ".join(p for p in (*self._confirmed_parts, self._interim) if p).strip()
        return {
            "text": full,
            "source_text": self.source_text,
            "translated": self.translate_mode and bool(self._translated_chunks),
            "pcm_bytes": pcm_bytes,
            "duration_ms": dur_ms,
            "model": self.model,
            "ws_error": self._ws_error,
        }

    def cancel(self) -> None:
        self._recorder.cancel()
        with self._buf_lock:
            self._stream_ended = True
        self._wake_ev.set()

    def _candidate_keys_for_model(self, model: str) -> list[str]:
        scope = "dictate_translate" if self.translate_mode else "dictate_live"
        if self._pool is not None and hasattr(self._pool, "candidate_keys"):
            pool_keys = self._pool.candidate_keys(model, scope=scope)
            if pool_keys:
                return list(pool_keys)
        return list(self._keys)

    def _run_ws_thread(self) -> None:
        try:
            asyncio.run(self._ws_main())
        except Exception as exc:
            self._ws_error = str(exc)
        finally:
            self._done_ev.set()

    async def _run_single_connection(self, ws_connect: Any, model: str, key: str) -> bool:
        """Run one WebSocket session for (model, key). Returns True once audio/text completed."""
        url = f"{_WS_ENDPOINT}?key={key}"
        received_any = False
        async with ws_connect(url, open_timeout=6.0, close_timeout=2.0) as ws:
            setup = build_live_setup(model, mode=self.mode, target_language=self.target_language)
            await ws.send(json.dumps(setup))
            await asyncio.wait_for(ws.recv(), timeout=6.0)

            self.model = model
            self.translate_mode = (self.mode == "translate_en") or ("translate" in model.lower())
            if self._on_model_change is not None:
                try:
                    self._on_model_change(model)
                except Exception:
                    pass

            sender_done = asyncio.Event()
            send_cursor = [0]

            async def _sender() -> None:
                try:
                    while True:
                        chunks, ended = await asyncio.to_thread(self._wait_for_chunk_or_end, send_cursor[0])
                        if chunks:
                            for chunk in chunks:
                                payload = {
                                    "realtimeInput": {
                                        "audio": {
                                            "mimeType": "audio/pcm;rate=16000",
                                            "data": base64.b64encode(chunk).decode("ascii"),
                                        }
                                    }
                                }
                                await ws.send(json.dumps(payload))
                            send_cursor[0] += len(chunks)
                            continue
                        if ended:
                            await ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
                            return
                finally:
                    sender_done.set()

            async def _receiver() -> None:
                nonlocal received_any
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=1.2)
                    except asyncio.TimeoutError:
                        if sender_done.is_set():
                            return
                        continue
                    try:
                        msg = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(msg, dict):
                        continue
                    ev = extract_live_event(msg)
                    changed = False
                    if self.translate_mode:
                        if ev["translated"]:
                            self._translated_chunks.append(ev["translated"])
                            self._interim = ""
                            received_any = True
                            changed = True
                        elif ev["confirmed"]:
                            self._source_parts.append(ev["confirmed"])
                            if not self._translated_chunks:
                                self._interim = ev["confirmed"].strip()
                            received_any = True
                            changed = True
                        elif ev["interim"] and not self._translated_chunks:
                            self._interim = ev["interim"].strip()
                            received_any = True
                            changed = True
                    else:
                        if ev["confirmed"]:
                            self._confirmed_parts.append(ev["confirmed"].strip())
                            self._interim = ""
                            received_any = True
                            changed = True
                        elif ev["interim"]:
                            self._interim = ev["interim"].strip()
                            received_any = True
                            changed = True
                    if changed and self._on_update is not None:
                        self._on_update(self.confirmed_text, self._interim, self._level)
                    if ev["done"] and sender_done.is_set() and not self._has_pending_audio(send_cursor[0]):
                        return

            sender_task = asyncio.create_task(_sender())
            receiver_task = asyncio.create_task(_receiver())
            await sender_task
            try:
                await asyncio.wait_for(receiver_task, timeout=2.5)
            except asyncio.TimeoutError:
                receiver_task.cancel()
            return True

    async def _ws_main(self) -> None:
        import websockets

        scope = "dictate_translate" if self.translate_mode else "dictate_live"
        last_err: Optional[Exception] = None
        for model in self._models:
            keys = self._candidate_keys_for_model(model)
            for key in keys:
                with self._buf_lock:
                    if self._stream_ended and not self._captured_chunks:
                        return
                try:
                    await self._run_single_connection(websockets.connect, model, key)
                    if self._pool is not None and hasattr(self._pool, "mark_ok"):
                        self._pool.mark_ok(key, model, scope=scope)
                    return
                except Exception as exc:
                    last_err = exc
                    status = _extract_ws_status(exc)
                    if self._pool is not None and hasattr(self._pool, "mark_cooldown"):
                        cool = 60.0 if status in (401, 403, 429) else 15.0
                        self._pool.mark_cooldown(key, model, cool, scope=scope)
                    # Stop rotating once real transcription has already arrived on this call.
                    if self._confirmed_parts or self._translated_chunks or self._source_parts:
                        self._ws_error = str(exc)
                        return
                    continue
        if last_err is not None:
            self._ws_error = str(last_err)


__all__ = [
    "LiveTranscribeSession",
    "WaveInPCMRecorder",
    "build_live_setup",
    "compute_pcm16_rms",
    "extract_live_event",
    "extract_live_transcription",
    "pcm16_rms",
    "pcm_to_wav_bytes",
]
