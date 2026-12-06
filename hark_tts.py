"""Local TTS offload engine for hark (zero Gemini Live TPM cost for long-form reading).

Engine selection (auto):
  1. ``edge-tts`` + ``mpv``/``ffplay`` (if installed) — neural Thai/English voices.
  2. Windows built-in SAPI (``System.Speech.Synthesis.SpeechSynthesizer``) — zero deps.
  3. macOS ``say`` / Linux ``espeak-ng`` / ``espeak``.

Runs speech in a managed child subprocess so ``stop()`` halts playback immediately when the
user says "stop reading".
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Any, Optional

_THAI_RE = re.compile(r"[\u0E00-\u0E7F]")


def _detect_engine() -> str:
    if shutil.which("edge-tts") and (shutil.which("mpv") or shutil.which("ffplay")):
        return "edge-tts"
    if os.name == "nt":
        return "windows-sapi"
    if sys.platform == "darwin" and shutil.which("say"):
        return "macos-say"
    if shutil.which("espeak-ng") or shutil.which("espeak"):
        return "espeak"
    return "none"


def _pick_edge_voice(text: str, requested: str = "") -> str:
    if requested:
        return requested
    return "th-TH-PremwadeeNeural" if _THAI_RE.search(text) else "en-US-AriaNeural"


class LocalSpeaker:
    """Thread-safe managed background TTS player."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._tmp_dir: Optional[Path] = None
        self._engine: str = "none"

    def _cleanup_locked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
            except Exception:
                pass
            self._proc = None
        if self._tmp_dir is not None:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._tmp_dir = None

    def stop(self) -> dict[str, Any]:
        with self._lock:
            was_speaking = self._proc is not None and self._proc.poll() is None
            self._cleanup_locked()
        return {"status": "stopped" if was_speaking else "idle"}

    def status(self) -> dict[str, Any]:
        with self._lock:
            speaking = self._proc is not None and self._proc.poll() is None
            engine = self._engine if speaking else _detect_engine()
        return {"speaking": speaking, "engine": engine}

    def speak(self, text: str, *, voice: str = "", rate: int = 0) -> dict[str, Any]:
        clean = re.sub(r"\s+", " ", str(text or "")).strip()[:8000]
        if not clean:
            return {"error": "Nothing to speak."}
        engine = _detect_engine()
        if engine == "none":
            return {"error": "No local TTS engine available on this machine."}

        with self._lock:
            self._cleanup_locked()
            self._engine = engine
            tmp = Path(tempfile.mkdtemp(prefix="hark-tts-"))
            self._tmp_dir = tmp
            txt_file = tmp / "speech.txt"
            txt_file.write_text(clean, encoding="utf-8")

            try:
                if engine == "edge-tts":
                    mp3 = tmp / "speech.mp3"
                    v = _pick_edge_voice(clean, voice)
                    player = shutil.which("mpv") or shutil.which("ffplay")
                    play_cmd = [player, "--no-video", "--really-quiet", str(mp3)] if Path(player).name.lower().startswith("mpv") else [player, "-nodisp", "-autoexit", "-loglevel", "quiet", str(mp3)]
                    # Generate then play inside a lightweight Python wrapper subprocess so stop() kills both.
                    runner = (
                        "import subprocess, sys; "
                        f"subprocess.run(['edge-tts', '--voice', {v!r}, '--file', {str(txt_file)!r}, '--write-media', {str(mp3)!r}], check=True); "
                        f"subprocess.run({play_cmd!r}, check=False)"
                    )
                    self._proc = subprocess.Popen(
                        [sys.executable, "-c", runner],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                elif engine == "windows-sapi":
                    clamped_rate = max(-5, min(int(rate), 5))
                    ps_script = (
                        "Add-Type -AssemblyName System.Speech; "
                        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                        f"$s.Rate = {clamped_rate}; "
                        f"$t = [System.IO.File]::ReadAllText('{str(txt_file).replace(chr(92), '/')}', [System.Text.Encoding]::UTF8); "
                        "$s.Speak($t)"
                    )
                    self._proc = subprocess.Popen(
                        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                elif engine == "macos-say":
                    self._proc = subprocess.Popen(
                        ["say", "-f", str(txt_file)],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                else:
                    exe = shutil.which("espeak-ng") or shutil.which("espeak")
                    self._proc = subprocess.Popen(
                        [exe, "-f", str(txt_file)],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
            except Exception as exc:
                self._cleanup_locked()
                return {"error": f"Local TTS failed: {exc}"}

        return {"status": "speaking_local", "engine": engine, "chars": len(clean)}


SPEAKER = LocalSpeaker()
