"""Production Minimal Floating Dictate HUD (stdlib tkinter + Win32 ctypes).

Renders a rounded, translucent, non-activating pill at the bottom-center of the
active screen (Superwhisper / Raycast aesthetic) with:
- Top micro-bar: glowing status dot, mode & elapsed timer, active model badge
- Live transcript viewport: 2-3 lines (supports confirmed + partial text)
- Smooth 14-bar acoustic pulse strip while recording/transcribing

Uses ``WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST`` on Windows so it
NEVER steals keyboard focus from the app the user is typing into, and consumes
0% CPU while hidden.
"""

from __future__ import annotations

import ctypes
import math
import os
import queue
import threading
import time
from typing import Any, Optional

CHROMA_KEY = "#010203"
HUD_WIDTH = 460
HUD_HEIGHT = 104
HUD_RADIUS = 18
HUD_BOTTOM_MARGIN = 190
HUD_RIGHT_MARGIN = 24

_DONE_TTL_SEC = 4.2
_ERROR_TTL_SEC = 4.8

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
    "recording": {"accent": "#3dd68c", "halo": "#1b4d37", "border": "#265c44", "pill": "#12151d"},
    "transcribing": {"accent": "#6cb4ff", "halo": "#1d3a5c", "border": "#284c73", "pill": "#12151d"},
    "done": {"accent": "#3dd68c", "halo": "#1b4d37", "border": "#265c44", "pill": "#12151d"},
    "error": {"accent": "#f26c72", "halo": "#541f25", "border": "#7a2c34", "pill": "#181316"},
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
    partial_text: str = "",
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
        live_preview = " ".join(f"{text} {partial_text}".split())
        if live_preview:
            if len(live_preview) > 135:
                live_preview = "…" + live_preview[-134:]
            return header, live_preview
        return header, f"Speak now · Press {hotkey} to stop and paste"
    if norm == "transcribing":
        dur = f" ({elapsed_sec:.1f}s)" if elapsed_sec > 0 else ""
        preview = " ".join(str(text or partial_text or "").split())
        body = (preview[:132] + "…") if len(preview) > 135 else (preview or "Converting speech to text…")
        return f"Transcribing ({mode_label}){dur}…", body
    if norm == "done":
        win = str(target_window or "").strip()
        if pasted and win:
            header = f"Pasted to {win[:34]}"
        elif pasted:
            header = "Pasted at cursor"
        else:
            header = "Dictation captured"
        preview = " ".join(str(text or "").split())
        if len(preview) > 140:
            preview = preview[:137] + "…"
        return header, preview or "(empty transcript)"
    if norm == "error":
        msg = " ".join(str(error or "Dictation failed").split())
        return "Dictate error", (msg[:137] + "…") if len(msg) > 140 else msg
    return "", ""


def _rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
    """Polygon points for a smooth rounded rectangle on tkinter Canvas."""
    return [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]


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
    """Thread-safe minimal floating HUD for cross-window Dictate status and transcript preview."""

    def __init__(self, *, enabled: Optional[bool] = None) -> None:
        self._enabled = (os.name == "nt") if enabled is None else bool(enabled)
        self._lock = threading.Lock()
        self._cmd_q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._state: dict[str, Any] = {
            "phase": "hidden",
            "mode": "smart",
            "model": "gemini-3.5-transcribe",
            "started_at": 0.0,
            "elapsed_sec": 0.0,
            "text": "",
            "partial_text": "",
            "level": 0.0,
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

    def show_recording(
        self,
        mode: str = "smart",
        *,
        hotkey: str = "Alt+Shift+D",
        model: str = "gemini-3.5-transcribe",
    ) -> None:
        _cue_beep(880, 55)
        self._update({
            "phase": "recording",
            "mode": mode,
            "model": model or "gemini-3.5-transcribe",
            "started_at": time.monotonic(),
            "elapsed_sec": 0.0,
            "text": "",
            "partial_text": "",
            "level": 0.0,
            "target_window": "",
            "pasted": False,
            "hotkey": hotkey or "Alt+Shift+D",
            "error": "",
            "hide_at": 0.0,
        })

    def update_partial(self, partial_text: str, *, confirmed_text: Optional[str] = None, level: Optional[float] = None) -> None:
        """Update live streaming transcript text and optional mic RMS level (0.0..1.0)."""
        patch: dict[str, Any] = {"partial_text": str(partial_text or "")}
        if confirmed_text is not None:
            patch["text"] = str(confirmed_text)
        if level is not None:
            patch["level"] = max(0.0, min(1.0, float(level)))
        self._update(patch)

    def set_model(self, model: str) -> None:
        """Update the displayed model badge during live rotation/fallback."""
        mid = str(model or "").strip()
        if mid:
            self._update({"model": mid})

    def show_transcribing(self, mode: str = "smart", *, duration_ms: int = 0) -> None:
        _cue_beep(660, 45)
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
            "partial_text": "",
            "target_window": str(target_window or ""),
            "pasted": bool(pasted),
            "error": "",
            "hide_at": time.monotonic() + max(1.0, float(ttl)),
        })

    def show_error(self, error: str, *, mode: str = "smart", ttl: float = _ERROR_TTL_SEC) -> None:
        _cue_beep(340, 100)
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
            root.configure(bg=CHROMA_KEY)
            if os.name == "nt":
                root.attributes("-transparentcolor", CHROMA_KEY)
                try:
                    root.attributes("-alpha", 0.95)
                except Exception:
                    pass
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            # Bottom-right, clear of the app's centred dock (the HUD used to sit on top of it).
            win_x = max(12, sw - HUD_WIDTH - HUD_RIGHT_MARGIN)
            win_y = max(12, sh - HUD_HEIGHT - HUD_BOTTOM_MARGIN)
            root.geometry(f"{HUD_WIDTH}x{HUD_HEIGHT}+{win_x}+{win_y}")
            root.withdraw()

            canvas = tk.Canvas(
                root, width=HUD_WIDTH, height=HUD_HEIGHT,
                bg=CHROMA_KEY, highlightthickness=0, bd=0,
            )
            canvas.pack(fill="both", expand=True)

            visible = False
            cur = self.snapshot()

            def _show_window() -> None:
                nonlocal visible
                if not visible:
                    root.deiconify()
                    root.update_idletasks()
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
                accent, halo, border, pill = theme["accent"], theme["halo"], theme["border"], theme["pill"]
                elapsed = (now - float(st.get("started_at") or now)) if phase == "recording" else float(st.get("elapsed_sec") or 0.0)
                header, body = build_hud_copy(
                    phase,
                    mode=str(st.get("mode") or "smart"),
                    elapsed_sec=elapsed,
                    text=str(st.get("text") or ""),
                    partial_text=str(st.get("partial_text") or ""),
                    target_window=str(st.get("target_window") or ""),
                    pasted=bool(st.get("pasted")),
                    hotkey=str(st.get("hotkey") or "Alt+Shift+D"),
                    error=str(st.get("error") or ""),
                )
                model_tag = str(st.get("model") or "gemini-3.5-transcribe")
                if len(model_tag) > 22:
                    model_tag = model_tag[:21] + "…"

                canvas.delete("all")
                # Rounded frosted dark pill
                pts = _rounded_rect_points(2, 2, HUD_WIDTH - 3, HUD_HEIGHT - 3, HUD_RADIUS)
                canvas.create_polygon(pts, smooth=True, fill=pill, outline=border, width=1.5)

                # Glowing status dot (halo + core)
                pulse = 1.0 + (0.28 * math.sin(now * 6.0) if phase in ("recording", "transcribing") else 0.0)
                hr, cr = 8.5 * pulse, 4.5
                canvas.create_oval(22 - hr, 24 - hr, 22 + hr, 24 + hr, fill=halo, outline="")
                canvas.create_oval(22 - cr, 24 - cr, 22 + cr, 24 + cr, fill=accent, outline="")

                # Top micro-bar: status header (left) + model pill (right)
                canvas.create_text(
                    38, 24, text=header, fill="#f4f6fa", anchor="w",
                    font=("Segoe UI", 10, "bold"),
                )
                canvas.create_text(
                    HUD_WIDTH - 18, 24, text=model_tag, fill="#6e7a91", anchor="e",
                    font=("Consolas", 8),
                )

                # Subtle divider line
                canvas.create_line(18, 39, HUD_WIDTH - 18, 39, fill="#1f2430", width=1)

                # Live transcript viewport (2 lines wrapped)
                is_partial_only = phase == "recording" and not st.get("text") and bool(st.get("partial_text"))
                body_color = "#f8a8ac" if phase == "error" else ("#9aa5b8" if is_partial_only else "#d4dbe8")
                canvas.create_text(
                    18, 46, text=body, fill=body_color,
                    anchor="nw", width=HUD_WIDTH - 36, font=("Segoe UI", 9),
                )

                # Minimalist 14-bar acoustic pulse strip along bottom-right while active
                if phase in ("recording", "transcribing"):
                    lvl = float(st.get("level") or 0.0)
                    base_amp = 4.0 + (8.0 * lvl if lvl > 0.02 else 5.5)
                    bar_start_x = HUD_WIDTH - 114
                    for idx in range(14):
                        wave = abs(math.sin(now * (7.2 if phase == "recording" else 3.8) + idx * 0.55))
                        h = 2.5 + base_amp * wave
                        bx = bar_start_x + idx * 7
                        canvas.create_line(bx, HUD_HEIGHT - 13 - h / 2, bx, HUD_HEIGHT - 13 + h / 2, fill=accent, width=2)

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
                delay = 60 if phase in ("recording", "transcribing") else 200
                root.after(delay, _tick)

            root.after(20, _tick)
            root.mainloop()
        except Exception:
            pass


DICTATE_HUD = DictateHUD()
__all__ = ["CHROMA_KEY", "DICTATE_HUD", "DictateHUD", "build_hud_copy", "format_elapsed"]
