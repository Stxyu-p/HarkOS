"""Non-activating Floating Dictate HUD (stdlib tkinter + Win32 ctypes).

Shows a compact always-on-top pill at the bottom-center of the active screen
whenever Dictate is recording, transcribing, done (with the captured text),
or errored. Uses ``WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST`` on
Windows so it NEVER steals keyboard focus from the app the user is typing into.
"""

from __future__ import annotations

import ctypes
import math
import os
import queue
import threading
import time
from typing import Any, Optional

HUD_WIDTH = 420
HUD_HEIGHT = 86
HUD_BOTTOM_MARGIN = 64

_DONE_TTL_SEC = 4.0
_ERROR_TTL_SEC = 4.5

_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_GWL_EXSTYLE = -20
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_HWND_TOPMOST = -1

_STATE_THEME: dict[str, dict[str, str]] = {
    "recording": {"accent": "#3dd68c", "border": "#265c44", "badge": "RECORDING"},
    "transcribing": {"accent": "#6cb4ff", "border": "#284c73", "badge": "TRANSCRIBING"},
    "done": {"accent": "#3dd68c", "border": "#265c44", "badge": "DONE"},
    "error": {"accent": "#f26c72", "border": "#6e2a30", "badge": "ERROR"},
}


def format_elapsed(seconds: float) -> str:
    """Format recording elapsed seconds as MM:SS."""
    sec = max(0, int(seconds))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def build_hud_copy(
    phase: str,
    *,
    mode: str = "smart",
    elapsed_sec: float = 0.0,
    text: str = "",
    target_window: str = "",
    pasted: bool = False,
    hotkey: str = "Alt+Shift+D",
    error: str = "",
) -> tuple[str, str]:
    """Build deterministic (header, body) lines for the HUD pill."""
    norm = str(phase or "idle").strip().lower()
    mode_label = str(mode or "smart").replace("_", " ")
    if norm == "recording":
        header = f"Listening ({mode_label}) · {format_elapsed(elapsed_sec)}"
        body = f"Speak now · Press {hotkey} to stop and paste"
        return header, body
    if norm == "transcribing":
        dur = f" ({elapsed_sec:.1f}s)" if elapsed_sec > 0 else ""
        return f"Transcribing ({mode_label}){dur}…", "Converting speech to text…"
    if norm == "done":
        win = str(target_window or "").strip()
        if pasted and win:
            header = f"Pasted to {win[:34]}"
        elif pasted:
            header = "Pasted at cursor"
        else:
            header = "Dictation captured"
        preview = " ".join(str(text or "").split())
        if len(preview) > 120:
            preview = preview[:117] + "…"
        return header, preview or "(empty transcript)"
    if norm == "error":
        msg = " ".join(str(error or "Dictation failed").split())
        return "Dictate error", (msg[:117] + "…") if len(msg) > 120 else msg
    return "", ""


def _apply_noactivate_style(hwnd: int) -> bool:
    """Apply WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST on Windows."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        u32 = ctypes.windll.user32
        get_wl = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
        set_wl = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
        style = int(get_wl(hwnd, _GWL_EXSTYLE))
        new_style = style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW | _WS_EX_TOPMOST
        set_wl(hwnd, _GWL_EXSTYLE, new_style)
        u32.SetWindowPos(
            hwnd, _HWND_TOPMOST, 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
        )
        return True
    except Exception:
        return False


def _cue_beep(freq: int, ms: int) -> None:
    """Subtle non-blocking audible cue on Windows (skipped under pytest)."""
    if os.name != "nt" or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        import winsound
        threading.Thread(target=winsound.Beep, args=(int(freq), int(ms)), daemon=True).start()
    except Exception:
        pass


class DictateHUD:
    """Thread-safe floating HUD for cross-window Dictate status and transcript preview."""

    def __init__(self, *, enabled: Optional[bool] = None) -> None:
        self._enabled = (os.name == "nt") if enabled is None else bool(enabled)
        self._lock = threading.Lock()
        self._cmd_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._state: dict[str, Any] = {
            "phase": "hidden",
            "mode": "smart",
            "started_at": 0.0,
            "elapsed_sec": 0.0,
            "text": "",
            "target_window": "",
            "pasted": False,
            "hotkey": "Alt+Shift+D",
            "error": "",
            "hide_at": 0.0,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _ensure_started(self) -> None:
        if not self._enabled or os.environ.get("PYTEST_CURRENT_TEST"):
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="hark-dictate-hud", daemon=True)
            self._thread.start()

    def _update(self, patch: dict[str, Any]) -> None:
        with self._lock:
            self._state.update(patch)
            snap = dict(self._state)
        self._ensure_started()
        self._cmd_q.put(snap)

    def show_recording(self, mode: str = "smart", *, hotkey: str = "Alt+Shift+D") -> None:
        _cue_beep(880, 65)
        self._update({
            "phase": "recording",
            "mode": mode,
            "started_at": time.monotonic(),
            "elapsed_sec": 0.0,
            "text": "",
            "target_window": "",
            "pasted": False,
            "hotkey": hotkey or "Alt+Shift+D",
            "error": "",
            "hide_at": 0.0,
        })

    def show_transcribing(self, mode: str = "smart", *, duration_ms: int = 0) -> None:
        _cue_beep(660, 55)
        self._update({
            "phase": "transcribing",
            "mode": mode,
            "elapsed_sec": max(0.0, float(duration_ms) / 1000.0),
            "error": "",
            "hide_at": 0.0,
        })

    def show_result(
        self,
        text: str,
        *,
        mode: str = "smart",
        target_window: str = "",
        pasted: bool = False,
        ttl: float = _DONE_TTL_SEC,
    ) -> None:
        self._update({
            "phase": "done",
            "mode": mode,
            "text": str(text or ""),
            "target_window": str(target_window or ""),
            "pasted": bool(pasted),
            "error": "",
            "hide_at": time.monotonic() + max(1.0, float(ttl)),
        })

    def show_error(self, error: str, *, mode: str = "smart", ttl: float = _ERROR_TTL_SEC) -> None:
        _cue_beep(340, 110)
        self._update({
            "phase": "error",
            "mode": mode,
            "error": str(error or "Dictation failed"),
            "hide_at": time.monotonic() + max(1.5, float(ttl)),
        })

    def hide(self) -> None:
        self._update({"phase": "hidden", "hide_at": 0.0})

    def stop(self) -> None:
        self._stop_event.set()
        self._cmd_q.put({"phase": "stop"})

    def _run_loop(self) -> None:
        try:
            import tkinter as tk

            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.configure(bg="#111319")
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            win_x = max(12, (sw - HUD_WIDTH) // 2)
            win_y = max(12, sh - HUD_HEIGHT - HUD_BOTTOM_MARGIN)
            root.geometry(f"{HUD_WIDTH}x{HUD_HEIGHT}+{win_x}+{win_y}")
            root.withdraw()

            canvas = tk.Canvas(
                root, width=HUD_WIDTH, height=HUD_HEIGHT,
                bg="#111319", highlightthickness=0, bd=0,
            )
            canvas.pack(fill="both", expand=True)

            visible = False
            style_applied = False
            cur = self.snapshot()

            def _show_window() -> None:
                nonlocal visible, style_applied
                if not visible:
                    root.deiconify()
                    root.update_idletasks()
                    if not style_applied:
                        style_applied = _apply_noactivate_style(root.winfo_id())
                    else:
                        _apply_noactivate_style(root.winfo_id())
                    visible = True

            def _hide_window() -> None:
                nonlocal visible
                if visible:
                    root.withdraw()
                    visible = False

            def _paint(st: dict[str, Any], now: float) -> None:
                phase = str(st.get("phase") or "hidden")
                theme = _STATE_THEME.get(phase, _STATE_THEME["recording"])
                accent = theme["accent"]
                border = theme["border"]
                elapsed = (now - float(st.get("started_at") or now)) if phase == "recording" else float(st.get("elapsed_sec") or 0.0)
                header, body = build_hud_copy(
                    phase,
                    mode=str(st.get("mode") or "smart"),
                    elapsed_sec=elapsed,
                    text=str(st.get("text") or ""),
                    target_window=str(st.get("target_window") or ""),
                    pasted=bool(st.get("pasted")),
                    hotkey=str(st.get("hotkey") or "Alt+Shift+D"),
                    error=str(st.get("error") or ""),
                )

                canvas.delete("all")
                canvas.create_rectangle(1, 1, HUD_WIDTH - 2, HUD_HEIGHT - 2, fill="#14171f", outline=border, width=2)

                # Pulsing status dot on top-left
                pulse = 1.0 + (0.28 * math.sin(now * 6.0) if phase in ("recording", "transcribing") else 0.0)
                r = 5.0 * pulse
                canvas.create_oval(18 - r, 22 - r, 18 + r, 22 + r, fill=accent, outline="")

                # Header line
                canvas.create_text(
                    32, 22, text=header, fill="#f2f4f8", anchor="w",
                    font=("Segoe UI", 10, "bold"),
                )

                # Compact live pulse bars on top-right while recording / transcribing
                if phase in ("recording", "transcribing"):
                    bar_base_x = HUD_WIDTH - 66
                    for idx in range(7):
                        amp = 4 + 8 * abs(math.sin(now * (7.5 if phase == "recording" else 4.2) + idx * 0.7))
                        x0 = bar_base_x + idx * 7
                        canvas.create_line(x0, 22 - amp / 2, x0, 22 + amp / 2, fill=accent, width=3)

                # Body / transcript preview (2 lines wrapped)
                canvas.create_text(
                    18, 42, text=body, fill="#c4cbd9" if phase != "error" else "#f8a8ac",
                    anchor="nw", width=HUD_WIDTH - 36, font=("Segoe UI", 9),
                )

            def _tick() -> None:
                nonlocal cur
                if self._stop_event.is_set():
                    root.destroy()
                    return
                while True:
                    try:
                        nxt = self._cmd_q.get_nowait()
                    except queue.Empty:
                        break
                    if nxt.get("phase") == "stop":
                        root.destroy()
                        return
                    cur = nxt

                now = time.monotonic()
                phase = str(cur.get("phase") or "hidden")
                hide_at = float(cur.get("hide_at") or 0.0)
                if phase in ("done", "error") and hide_at > 0 and now >= hide_at:
                    cur = {**cur, "phase": "hidden", "hide_at": 0.0}
                    phase = "hidden"

                if phase == "hidden":
                    _hide_window()
                    root.after(150, _tick)
                    return

                _show_window()
                _paint(cur, now)
                delay = 65 if phase in ("recording", "transcribing") else 200
                root.after(delay, _tick)

            root.after(20, _tick)
            root.mainloop()
        except Exception:
            pass


DICTATE_HUD = DictateHUD()
__all__ = ["DICTATE_HUD", "DictateHUD", "build_hud_copy", "format_elapsed"]
