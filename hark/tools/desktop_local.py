"""Clipboard, active-window, and local desktop timer internals for hark tools.

Extracted mechanically from ``hark_tools.py`` (Clipboard / Active Window /
Local Desktop Timers cluster, lines 789-1027 at rev 2578002) — pure code
motion, with the deliberate seam change required for the facade contract:
``_core``/``_local_tts_voice`` and the timer/clipboard monkeypatch points
are passed in by ``hark_tools`` wrappers at call time (``core_resolver``,
``timers``, ``timer_file``, ``notify_fn``, ``clipboard_text_fn``,
``window_title_fn``), so tests patching ``hark_tools`` still reach the real
consumers. ``_TIMERS``/``_TIMER_LOCK`` here are the single shared instances
re-exported by the facade.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from hark.core.paths import resolve_user_paths


def _core_from_resolver(core_resolver=None):
    """Resolve the live hark_core module without importing hark_tools."""
    if core_resolver is not None:
        return core_resolver()
    return sys.modules.get("hark_core")


def _local_tts_voice_for_core(core=None) -> str:
    """The chosen local TTS voice, or "" for language auto-pick."""
    if core is None:
        return ""
    voice = str(core.load_settings().get("tts_voice") or "auto").strip()
    return "" if voice in ("", "auto") else voice


def _call_notify(notify_fn, label, seconds, core_resolver=None, tts_muted_fn=None, local_tts_voice_fn=None):
    """Call the active timer notifier, tolerating facade/test signatures."""
    fn = notify_fn if callable(notify_fn) else _notify_timer
    try:
        return fn(label, seconds, core_resolver=core_resolver,
                  tts_muted_fn=tts_muted_fn, local_tts_voice_fn=local_tts_voice_fn)
    except TypeError:
        pass
    try:
        return fn(label, seconds)
    except TypeError:
        return fn(label)


# ── Clipboard, Active Window & Local Desktop Timers ─────────────────────────────────────────────

_SECRET_CLIP_RE = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{30,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY)",
    re.I,
)


def _get_clipboard_text() -> str:
    if os.name == "nt":
        CF_UNICODETEXT = 13
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.GetClipboardData.restype = ctypes.c_void_p
        if not user32.OpenClipboard(0):
            raise RuntimeError("Clipboard is busy.")
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    if sys.platform == "darwin":
        return subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3, check=True).stdout
    for cmd in (["wl-paste", "--no-newline"], ["xclip", "-o", "-selection", "clipboard"]):
        if shutil.which(cmd[0]):
            return subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=True).stdout
    raise RuntimeError("No clipboard utility found on this OS.")


def read_clipboard(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, clipboard_text_fn=None) -> dict[str, Any]:
    """Read plain text currently copied to the user's clipboard (secret-guarded)."""
    try:
        text = clipboard_text_fn() if callable(clipboard_text_fn) else _get_clipboard_text()
    except Exception as exc:
        return {"error": f"Could not read clipboard: {exc}"}
    text = str(text or "").strip()
    if not text:
        return {"status": "empty", "text": ""}
    if _SECRET_CLIP_RE.search(text):
        return {"refused": True, "layer": "secrets", "reason": "clipboard looks like a key or secret"}
    limit = 4000
    truncated = len(text) > limit
    return {"status": "ok", "chars": len(text), "truncated": truncated, "text": text[:limit]}


def _get_active_window_title() -> str:
    if os.name == "nt":
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    if sys.platform == "darwin":
        out = subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to get name of first process whose frontmost is true'],
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout
        return out.strip()
    if shutil.which("xdotool"):
        return subprocess.run(["xdotool", "getactivewindow", "getwindowname"], capture_output=True, text=True, timeout=3, check=True).stdout.strip()
    return ""


def active_window(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, window_title_fn=None) -> dict[str, Any]:
    """Return the title of the currently focused desktop window (<5ms, no screenshot)."""
    try:
        title = window_title_fn() if callable(window_title_fn) else _get_active_window_title()
    except Exception as exc:
        return {"error": f"Could not read active window: {exc}"}
    return {"status": "ok", "title": title or "(none)"}


_TIMER_LOCK = threading.Lock()
_TIMERS: dict[str, dict[str, Any]] = {}
def _default_timer_path() -> Path:
    """Keep persisted reminders alongside the active HARK user profile."""
    return resolve_user_paths().root / "timers.json"


_TIMER_FILE: Optional[Path] = None


def _save_timers_locked(timers=None, timer_file=None) -> None:
    """Persist pending timers so a gateway restart cannot silently swallow them."""
    timers = _TIMERS if timers is None else timers
    rows = [
        {"id": tid, "label": t["label"], "ends_at": t["ends_at"]}
        for tid, t in timers.items() if not t["fired"]
    ]
    timer_path = timer_file or _TIMER_FILE or _default_timer_path()
    try:
        timer_path.parent.mkdir(parents=True, exist_ok=True)
        timer_path.write_text(json.dumps(rows), encoding="utf-8")
    except OSError:
        pass


def _tts_muted(core_resolver=None) -> bool:
    """A test run must not speak or beep; hark_tts owns the same rule."""
    try:
        return bool(_core_from_resolver(core_resolver)._tts()._muted())
    except Exception:
        return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _notify_timer(label: str, seconds: float = 0, core_resolver=None, tts_muted_fn=None, local_tts_voice_fn=None) -> dict[str, Any]:
    """Alert the user a timer fired: speak the label, beep only if speech failed."""
    thai = bool(re.search(r"[\u0E00-\u0E7F]", label))
    spoken = f"หมดเวลาแล้ว {label}" if thai else f"Timer finished. {label}"
    result: dict[str, Any] = {"label": label, "seconds": round(seconds)}
    try:
        _core_from_resolver(core_resolver).PROGRESS_BUS.emit("timer", "fired", label, status="done", meta={"label": label, "seconds": round(seconds)})
    except Exception:
        pass
    try:
        # A reminder must never wait out the full reading retry budget.
        voice = local_tts_voice_fn() if callable(local_tts_voice_fn) else _local_tts_voice_for_core(_core_from_resolver(core_resolver))
        tts_res = _core_from_resolver(core_resolver)._tts().SPEAKER.speak(spoken, voice=voice, attempts=1, timeout=8)
    except Exception as exc:
        tts_res = {"error": f"{type(exc).__name__}: {exc}"}
    if "error" in tts_res:
        result["speech_error"] = tts_res["error"]
        if os.name == "nt" and not (tts_muted_fn() if callable(tts_muted_fn) else _tts_muted(core_resolver=core_resolver)):
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:
                pass
    elif tts_res.get("status") == "stopped":
        # User stopped the reminder mid-synthesis: nothing played, and the
        # failure beep is for speech failures, not for an explicit stop.
        result["status"] = "stopped"
    else:
        result["engine"] = tts_res.get("engine", "")
    return result


def _schedule_locked(tid: str, label: str, ends_at: float, secs: float, timers=None, timer_file=None, core_resolver=None, notify_fn=None, tts_muted_fn=None, local_tts_voice_fn=None) -> None:
    timers = _TIMERS if timers is None else timers
    timer_path = timer_file or _TIMER_FILE or _default_timer_path()

    def _fire() -> None:
        with _TIMER_LOCK:
            rec = timers.get(tid)
            if rec:
                rec["fired"] = True
            _save_timers_locked(timers=timers, timer_file=timer_path)
        _call_notify(notify_fn, label, secs, core_resolver, tts_muted_fn, local_tts_voice_fn)

    handle = threading.Timer(max(0.0, secs), _fire)
    handle.daemon = True
    timers[tid] = {"label": label, "ends_at": ends_at, "fired": False, "handle": handle}
    handle.start()


def _restore_timers(timers=None, timer_file=None, core_resolver=None, notify_fn=None, tts_muted_fn=None, local_tts_voice_fn=None) -> dict[str, int]:
    """Re-arm timers saved before a restart; announce ones that expired while down."""
    timers = _TIMERS if timers is None else timers
    timer_path = timer_file or _TIMER_FILE or _default_timer_path()
    try:
        rows = json.loads(timer_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"restored": 0, "missed": 0}
    restored = missed = 0
    for row in rows if isinstance(rows, list) else []:
        try:
            tid, label, ends_at = str(row["id"]), str(row["label"])[:120], float(row["ends_at"])
        except (KeyError, TypeError, ValueError):
            continue
        left = ends_at - time.time()
        with _TIMER_LOCK:
            if left < 1:
                timers[tid] = {"label": label, "ends_at": ends_at, "fired": True,
                                "handle": threading.Timer(0, lambda: None)}
                missed += 1
            else:
                _schedule_locked(tid, label, ends_at, left, timers=timers, timer_file=timer_path, core_resolver=core_resolver, notify_fn=notify_fn, tts_muted_fn=tts_muted_fn, local_tts_voice_fn=local_tts_voice_fn)
                restored += 1
        if left < 1:
            late = threading.Timer(0.5, lambda l=label, s=-left: _call_notify(notify_fn, l, s, core_resolver, tts_muted_fn, local_tts_voice_fn))
            late.daemon = True
            late.start()
    with _TIMER_LOCK:
        _save_timers_locked(timers=timers, timer_file=timer_path)
    return {"restored": restored, "missed": missed}


def set_timer(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, timers=None, timer_file=None, core_resolver=None, notify_fn=None, tts_muted_fn=None, local_tts_voice_fn=None) -> dict[str, Any]:
    """Set, list, or cancel a local desktop countdown reminder (no iPhone required)."""
    timers = _TIMERS if timers is None else timers
    timer_path = timer_file or _TIMER_FILE or _default_timer_path()
    action = str(args.get("action") or "set").strip().lower()
    if action == "list":
        now = time.time()
        with _TIMER_LOCK:
            for tid in [k for k, v in timers.items() if v["fired"] and now - v["ends_at"] > 300]:
                timers.pop(tid, None)
            rows = [
                {
                    "id": tid,
                    "label": t["label"],
                    "fired": bool(t["fired"]),
                    "seconds_left": max(0, round(t["ends_at"] - now)),
                }
                for tid, t in timers.items()
            ]
        return {"status": "ok", "timers": rows}

    if action == "cancel":
        tid = str(args.get("timer_id") or "").strip()
        with _TIMER_LOCK:
            target = timers.pop(tid, None) if tid else None
            if target is None and not tid and len(timers) == 1:
                tid, target = timers.popitem()
            if target:
                _save_timers_locked(timers=timers, timer_file=timer_path)
        if not target:
            return {"error": "No matching timer to cancel."}
        target["handle"].cancel()
        return {"status": "cancelled", "id": tid, "label": target["label"]}

    # action == "set"
    try:
        secs = float(args.get("seconds") or 0) + float(args.get("minutes") or 0) * 60.0
    except (TypeError, ValueError):
        return {"error": "Provide seconds or minutes as a number."}
    if secs < 1 or secs > 86400:
        return {"error": "Timer must be between 1 second and 24 hours."}
    label = str(args.get("label") or "Reminder").strip()[:120] or "Reminder"
    tid = f"t-{os.urandom(3).hex()}"
    ends_at = time.time() + secs
    with _TIMER_LOCK:
        _schedule_locked(tid, label, ends_at, secs, timers=timers, timer_file=timer_path, core_resolver=core_resolver, notify_fn=notify_fn, tts_muted_fn=tts_muted_fn, local_tts_voice_fn=local_tts_voice_fn)
        _save_timers_locked(timers=timers, timer_file=timer_path)
    return {"status": "set", "id": tid, "label": label, "seconds": round(secs)}
