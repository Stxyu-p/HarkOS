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
_MIN_AUDIO_BYTES = 1024
_EDGE_ATTEMPTS = 3
_EDGE_TIMEOUT = 45
# Windows SAPI language ids (Attributes\Language is hex, no 0x prefix).
_TH_LANG = "41e"
_EN_LANGS = {"409", "809", "c09", "1009"}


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


def _sapi_languages() -> set[str]:
    found: set[str] = set()
    if os.name != "nt":
        return found
    try:
        import winreg

        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Speech\Voices\Tokens")
    except OSError:
        return found
    try:
        for index in range(winreg.QueryInfoKey(root)[0]):
            name = winreg.EnumKey(root, index)
            try:
                with winreg.OpenKey(root, name + r"\Attributes") as attrs:
                    found.add(str(winreg.QueryValueEx(attrs, "Language")[0]).strip().lower())
            except OSError:
                continue
    finally:
        root.Close()
    return found


def _sapi_supports(text: str) -> bool:
    """True only when an installed SAPI voice speaks the text's language."""
    languages = _sapi_languages()
    return bool(languages & {_TH_LANG}) if _THAI_RE.search(text) else bool(languages & _EN_LANGS)


def _edge_tts_to_file(voice: str, txt_file: Path, mp3: Path, *,
                      attempts: int = _EDGE_ATTEMPTS, timeout: int = _EDGE_TIMEOUT) -> tuple[bool, str]:
    """Synthesise speech, retrying transient service drops. Returns (ok, last_error)."""
    last = "no attempt made"
    for _ in range(attempts):
        try:
            done = subprocess.run(
                ["edge-tts", "--voice", voice, "--file", str(txt_file), "--write-media", str(mp3)],
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            last = f"timed out after {timeout}s"
            continue
        except OSError as exc:
            return False, f"could not start: {exc}"
        size = mp3.stat().st_size if mp3.exists() else 0
        if done.returncode == 0 and size >= _MIN_AUDIO_BYTES:
            return True, ""
        lines = (done.stderr or done.stdout or "").strip().splitlines()
        last = (lines[-1] if lines else f"exit {done.returncode} with {size} bytes of audio")[:300]
        try:
            mp3.unlink()
        except OSError:
            pass
    return False, last


class _MutedProc:
    """A player that never starts, so a test run makes no sound."""

    def poll(self) -> int:
        return 0

    def terminate(self) -> None:
        pass

    def wait(self, timeout: Optional[float] = None) -> int:
        return 0


def _muted() -> bool:
    """Under pytest nothing is played unless HARK_TTS_LIVE=1 asks for it."""
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return os.environ.get("HARK_TTS_LIVE", "").strip().lower() not in ("1", "true", "yes")


def _play(cmd: list[str]) -> Any:
    if _muted():
        return _MutedProc()
    return subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


class LocalSpeaker:
    """Thread-safe managed background TTS player."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._tmp_dir: Optional[Path] = None
        self._engine: str = "none"
        # Bumped by every speak()/stop() under _lock. A speak() synthesising
        # lock-free compares its generation before starting playback, so a
        # stop() issued mid-synthesis discards the late audio instead of
        # playing it after the user said stop.
        self._generation = 0

    def _alive(self) -> bool:
        proc = self._proc
        if proc is None:
            return False
        poll = getattr(proc, "poll", None)
        if poll is None:
            return False
        try:
            return poll() is None
        except Exception:
            return False

    def _cleanup_locked(self) -> None:
        if self._proc is not None:
            try:
                if self._alive():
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
        # Never waits on an in-flight synthesis: speak() holds _lock only for
        # short bookkeeping, and bumping _generation makes that synthesis
        # discard its result instead of starting playback after the stop.
        with self._lock:
            self._generation += 1
            was_speaking = self._alive() or self._tmp_dir is not None
            self._cleanup_locked()
        return {"status": "stopped" if was_speaking else "idle"}

    def status(self) -> dict[str, Any]:
        with self._lock:
            speaking = self._alive()
            engine = self._engine if speaking else _detect_engine()
        return {"speaking": speaking, "engine": engine}

    def speak(self, text: str, *, voice: str = "", rate: int = 0,
              attempts: int = _EDGE_ATTEMPTS, timeout: int = _EDGE_TIMEOUT) -> dict[str, Any]:
        clean = re.sub(r"\s+", " ", str(text or "")).strip()[:8000]
        if not clean:
            return {"error": "Nothing to speak."}
        engine = _detect_engine()
        if engine == "none":
            return {"error": "No local TTS engine available on this machine."}

        thai = bool(_THAI_RE.search(clean))
        problems: list[str] = []
        # Claim a generation and take over the speaker slot under the lock,
        # then synthesise lock-free: edge-tts can take attempts x timeout
        # (3 x 45s), and holding _lock across that made stop() wait for the
        # whole synthesis. Before every _play we re-check the generation;
        # a stop() (or a newer speak()) in between discards this result.
        with self._lock:
            self._cleanup_locked()
            self._generation += 1
            generation = self._generation
            tmp = Path(tempfile.mkdtemp(prefix="hark-tts-"))
            self._tmp_dir = tmp
        txt_file = tmp / "speech.txt"
        try:
            txt_file.write_text(clean, encoding="utf-8")
        except OSError:
            # A concurrent cleanup/stop removed tmp before the write;
            # report the same stopped shape as a mid-synthesis stop.
            return {"status": "stopped", "engine": engine, "chars": len(clean)}

        def _stale() -> bool:
            with self._lock:
                return self._generation != generation

        def _start_locked(cmd: list[str], engine_name: str, player_name: str) -> bool:
            """Start playback iff our generation still owns the slot.

            Caller must hold _lock. A stale generation leaves self._proc
            untouched (it belongs to the stopping/newer call) and records
            nothing."""
            if self._generation != generation:
                return False
            try:
                self._proc = _play(cmd)
            except OSError as exc:
                if engine_name == "edge-tts":
                    problems.append(f"player: could not start {Path(player_name).name}: {exc}")
                elif engine_name == "macos-say":
                    problems.append(f"say: could not start: {exc}")
                else:
                    problems.append(f"{engine_name}: could not start: {exc}")
                return False
            self._engine = engine_name
            return True

        # _play is invoked under _lock via _start_locked so stop() cannot
        # slip between the generation check and Popen. _MutedProc makes
        # this instant under pytest; a real Popen spawn is milliseconds.
        def cmd_for(engine_name: str) -> list[str]:
            if engine_name == "edge-tts":
                player = shutil.which("mpv") or shutil.which("ffplay")
                if Path(player).name.lower().startswith("mpv"):
                    return [player, "--no-video", "--really-quiet", str(mp3)]
                return [player, "-nodisp", "-autoexit", "-loglevel", "error", str(mp3)]
            if engine_name == "windows-sapi":
                clamped_rate = max(-5, min(int(rate), 5))
                ps_script = (
                    "Add-Type -AssemblyName System.Speech; "
                    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$s.Rate = {clamped_rate}; "
                    f"$t = [System.IO.File]::ReadAllText('{str(txt_file).replace(chr(92), '/')}', [System.Text.Encoding]::UTF8); "
                    "$s.Speak($t)"
                )
                return ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script]
            if engine_name == "macos-say":
                return ["say", "-f", str(txt_file)]
            exe = shutil.which("espeak-ng") or shutil.which("espeak")
            return [exe, "-f", str(txt_file)]

        def player_name_for(engine_name: str) -> str:
            if engine_name == "edge-tts":
                return shutil.which("mpv") or shutil.which("ffplay") or ""
            return engine_name

        stopped_result = {"status": "stopped", "engine": engine, "chars": len(clean)}

        if engine == "edge-tts":
            mp3 = tmp / "speech.mp3"
            ok, why = _edge_tts_to_file(_pick_edge_voice(clean, voice), txt_file, mp3,
                                        attempts=attempts, timeout=timeout)
            if _stale():
                shutil.rmtree(tmp, ignore_errors=True)
                return stopped_result
            if ok:
                with self._lock:
                    started = _start_locked(cmd_for("edge-tts"), "edge-tts",
                                            player_name_for("edge-tts"))
                if started:
                    return {"status": "speaking_local", "engine": "edge-tts", "chars": len(clean)}
                if _stale():
                    shutil.rmtree(tmp, ignore_errors=True)
                    return stopped_result
            else:
                problems.append(f"edge-tts: {why}")

        if _stale():
            shutil.rmtree(tmp, ignore_errors=True)
            return stopped_result

        if os.name == "nt":
            if _sapi_supports(clean):
                with self._lock:
                    started = _start_locked(cmd_for("windows-sapi"), "windows-sapi",
                                            player_name_for("windows-sapi"))
                if started:
                    return {"status": "speaking_local", "engine": "windows-sapi", "chars": len(clean)}
                if _stale():
                    shutil.rmtree(tmp, ignore_errors=True)
                    return stopped_result
            else:
                problems.append(f"windows-sapi: no {'Thai' if thai else 'English'} voice installed")
        elif sys.platform == "darwin" and shutil.which("say"):
            with self._lock:
                started = _start_locked(cmd_for("macos-say"), "macos-say",
                                        player_name_for("macos-say"))
            if started:
                return {"status": "speaking_local", "engine": "macos-say", "chars": len(clean)}
            if _stale():
                shutil.rmtree(tmp, ignore_errors=True)
                return stopped_result
        else:
            exe = shutil.which("espeak-ng") or shutil.which("espeak")
            if exe:
                with self._lock:
                    started = _start_locked(cmd_for("espeak"), "espeak",
                                            player_name_for("espeak"))
                if started:
                    return {"status": "speaking_local", "engine": "espeak", "chars": len(clean)}
                if _stale():
                    shutil.rmtree(tmp, ignore_errors=True)
                    return stopped_result
            else:
                problems.append("espeak: not installed")

        if _stale():
            shutil.rmtree(tmp, ignore_errors=True)
            return stopped_result
        with self._lock:
            if self._generation == generation:
                self._cleanup_locked()
        return {"error": "Local TTS produced no audio. " + " | ".join(problems)}


SPEAKER = LocalSpeaker()
