"""Ultra-Lean Floating Desktop Orb Overlay (stdlib tkinter + Win32 ctypes, 0% CPU when stopped)."""

from __future__ import annotations

import ctypes, math, os, sys, threading, time
from ctypes import wintypes
from typing import Any, Callable, Optional

CHROMA_KEY, ORB_SIZE, PILL_WIDTH, PILL_GAP = "#010203", 74, 256, 10
IDLE_FPS, ACTIVE_FPS, _RIPPLE_DURATION = 4, 30, 0.85
_IDLE_STATES = frozenset({"", "idle", "ready", "muted", "sleeping"})
_STOPPED_STATES = frozenset({"stopped", "hidden", "closed"})
_MOOD_COLORS: dict[str, tuple[str, str]] = {
    "idle": ("#e8ecf4", "#4a5680"), "listening": ("#f6ce80", "#e07e62"),
    "speaking": ("#6ae8b6", "#3da8b8"), "thinking": ("#9498fa", "#345cd4"),
    "dictate": ("#5eecd4", "#229490"), "tier4": ("#f8c456", "#ba7624"),
    "muted": ("#d4ac62", "#6e604c"), "error": ("#f26c72", "#a62e3e"),
}

def fps_for_state(state: str = "idle", *, hovering: bool = False, pending_tier4: bool = False, ripple_active: bool = False) -> int:
    """Adaptive FPS: 0 when stopped, 30 when active/hovered/tier4/ripple, else 4 (idle)."""
    norm = str(state or "").strip().lower()
    if norm in _STOPPED_STATES:
        return 0
    return ACTIVE_FPS if (hovering or pending_tier4 or ripple_active or norm not in _IDLE_STATES) else IDLE_FPS

def tick_ms_for_fps(fps: int) -> int:
    """Convert target FPS into tkinter ``after()`` delay in milliseconds."""
    val = int(fps or 0)
    return 0 if val <= 0 else max(16, int(round(1000.0 / val)))

def compute_edge_dock(x: int, y: int, orb_size: int, screen_w: int, screen_h: int, margin: int = 16) -> tuple[int, int, str]:
    """Snap orb softly to nearest horizontal edge while clamping vertically."""
    size = max(16, int(orb_size))
    sw, sh = max(size + margin * 2, int(screen_w)), max(size + margin * 2, int(screen_h))
    dock_x, side = (margin, "left") if (int(x) + size / 2.0) < sw / 2.0 else (sw - size - margin, "right")
    return dock_x, max(margin, min(sh - size - margin, int(y))), side

def compute_cursor_anchor(cursor_x: int, cursor_y: int, orb_size: int, screen_w: int, screen_h: int, offset: int = 24, margin: int = 12) -> tuple[int, int]:
    """Place orb cleanly beside cursor without overflowing screen edges."""
    size = max(16, int(orb_size))
    sw, sh = max(size + margin * 2, int(screen_w)), max(size + margin * 2, int(screen_h))
    cx, cy = int(cursor_x), int(cursor_y)
    tx = cx + offset if (cx + offset + size + margin <= sw) else (cx - size - offset)
    ty = (cy + offset) if (cy - size // 2 < margin) else (cy - size // 2)
    return max(margin, min(sw - size - margin, tx)), max(margin, min(sh - size - margin, ty))

def get_cursor_pos() -> Optional[tuple[int, int]]:
    """Read current Windows cursor coordinates via ctypes GetCursorPos."""
    if os.name != "nt":
        return None
    try:
        pt = wintypes.POINT()
        return (int(pt.x), int(pt.y)) if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)) else None
    except Exception:
        return None


class _Win32DropTarget:
    """Pure ctypes WM_DROPFILES hook (shell32.DragAcceptFiles + DragQueryFileW)."""

    GWL_WNDPROC, WM_DROPFILES = -4, 0x0233

    def __init__(self, hwnd: int, on_drop: Callable[[list[str]], None]) -> None:
        self.hwnd, self.on_drop, self._old_proc, self._proc_ref, self._attached = int(hwnd), on_drop, None, None, False

    def attach(self) -> bool:
        if os.name != "nt" or not self.hwnd:
            return False
        try:
            u32, s32, ptr_t = ctypes.windll.user32, ctypes.windll.shell32, ctypes.c_ssize_t
            wndproc_t = ctypes.WINFUNCTYPE(ptr_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            set_wl = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
            set_wl.argtypes, set_wl.restype = [wintypes.HWND, ctypes.c_int, ptr_t], ptr_t
            call_wp = u32.CallWindowProcW
            call_wp.argtypes, call_wp.restype = [ptr_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], ptr_t
            s32.DragAcceptFiles.argtypes, s32.DragFinish.argtypes = [wintypes.HWND, wintypes.BOOL], [wintypes.HANDLE]
            s32.DragQueryFileW.argtypes, s32.DragQueryFileW.restype = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT], wintypes.UINT

            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg != self.WM_DROPFILES:
                    return int(call_wp(self._old_proc, hwnd, msg, wparam, lparam))
                paths: list[str] = []
                try:
                    for i in range(int(s32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0))):
                        n = s32.DragQueryFileW(wparam, i, None, 0) + 1
                        buf = ctypes.create_unicode_buffer(n)
                        s32.DragQueryFileW(wparam, i, buf, n)
                        if buf.value:
                            paths.append(buf.value)
                finally:
                    s32.DragFinish(wparam)
                if paths:
                    try:
                        self.on_drop(paths)
                    except Exception:
                        pass
                return 0

            self._proc_ref = wndproc_t(_wndproc)
            self._old_proc = set_wl(self.hwnd, self.GWL_WNDPROC, int(ctypes.cast(self._proc_ref, ctypes.c_void_p).value))
            s32.DragAcceptFiles(self.hwnd, True)
            self._attached = True
            return True
        except Exception:
            self._attached = False
            return False

    def detach(self) -> None:
        if not self._attached or os.name != "nt":
            return
        try:
            ctypes.windll.shell32.DragAcceptFiles(self.hwnd, False)
            if self._old_proc:
                getattr(ctypes.windll.user32, "SetWindowLongPtrW", ctypes.windll.user32.SetWindowLongW)(self.hwnd, self.GWL_WNDPROC, int(self._old_proc))
        except Exception:
            pass
        self._attached, self._proc_ref = False, None


class FloatingOrbOverlay:
    """Lazy always-on-top native desktop floating orb with Dynamic Island micro-pill."""

    def __init__(self, *, on_drop: Optional[Callable[[list[str]], Any]] = None, on_toggle_call: Optional[Callable[[], Any]] = None,
                 on_approval: Optional[Callable[[str, bool], Any]] = None, status_provider: Optional[Callable[[], dict[str, Any]]] = None,
                 orb_size: int = ORB_SIZE) -> None:
        self.on_drop, self.on_toggle_call, self.on_approval, self.status_provider = on_drop, on_toggle_call, on_approval, status_provider
        self.orb_size = max(48, int(orb_size))
        self._lock, self._stop_event, self._thread = threading.Lock(), threading.Event(), None
        self._running = self._hovering = self._moved_during_drag = False
        self._dock_side, self._pos, self._screen = "right", (0, 0), (1920, 1080)
        self._snap_target, self._pending_tier4, self._drag_origin, self._drop_target = None, None, None, None
        self._ripple_until, self._last_seq = 0.0, 0
        self._state, self._last_step, self._last_detail = "idle", "Ready", "Click to talk · Drop files here"

    def is_running(self) -> bool:
        with self._lock:
            return self._running and (self._thread is None or self._thread.is_alive())

    def start(self) -> bool:
        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(target=self._run_loop, name="hark-floating-orb", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> bool:
        with self._lock:
            self._stop_event.set()
            thread, self._running, self._thread = self._thread, False, None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        return True

    def toggle(self, enabled: Optional[bool] = None) -> bool:
        want = (not self.is_running()) if enabled is None else bool(enabled)
        (self.start if want else self.stop)()
        return self.is_running()

    def snap_near_cursor(self, cursor_pos: Optional[tuple[int, int]] = None) -> tuple[int, int]:
        """Move orb cleanly beside cursor with a brief cyan targeting ripple (Point & Ask)."""
        pos = cursor_pos or get_cursor_pos() or (self._screen[0] // 2, self._screen[1] // 2)
        with self._lock:
            sw, sh = self._screen
            tx, ty = compute_cursor_anchor(pos[0], pos[1], self.orb_size, sw, sh)
            self._snap_target = self._pos = (tx, ty)
            self._dock_side = "left" if tx + self.orb_size // 2 < sw // 2 else "right"
            self._ripple_until = time.monotonic() + _RIPPLE_DURATION
            return tx, ty

    def handle_drop(self, paths: list[str]) -> bool:
        """Dispatch dropped file paths to ``on_drop`` (or emit onto PROGRESS_BUS)."""
        clean = [str(p).strip() for p in (paths or []) if str(p).strip()]
        if not clean:
            return False
        with self._lock:
            self._ripple_until = time.monotonic() + _RIPPLE_DURATION
            self._last_step, self._last_detail = f"Dropped {len(clean)} file(s)", os.path.basename(clean[0])
        if self.on_drop is not None:
            threading.Thread(target=self.on_drop, args=(clean,), daemon=True).start()
            return True
        bus = getattr(sys.modules.get("hark.core.events"), "PROGRESS_BUS", None)
        if bus is not None:
            bus.emit("progress", "orb.drop", self._last_step, meta={"paths": clean})
        return True

    def _poll_live_state(self) -> None:
        if self.status_provider is not None:
            try:
                snap = self.status_provider() or {}
                self._state = str(snap.get("state") or snap.get("mood") or "idle")
                self._last_step = str(snap.get("step") or self._last_step)[:48]
                self._last_detail = str(snap["detail"])[:72] if snap.get("detail") is not None else self._last_detail
                self._pending_tier4 = snap.get("tier4") if isinstance(snap.get("tier4"), dict) else None
                return
            except Exception:
                pass
        bus = getattr(sys.modules.get("hark.core.events"), "PROGRESS_BUS", None)
        events = bus.poll(self._last_seq) if bus is not None else []
        if events:
            ev = events[-1]
            self._last_seq = int(ev.get("seq") or self._last_seq)
            self._last_step, self._last_detail = str(ev.get("step") or self._last_step)[:48], str(ev.get("detail") or "")[:72]
            st = str(ev.get("status") or "").lower()
            self._state = "thinking" if st == "working" else ("error" if st == "error" else "idle")
        queue = getattr(sys.modules.get("hark.core.approvals"), "APPROVAL_QUEUE", None)
        if queue is not None:
            pending = [it for it in queue.list_pending() if getattr(it, "tier", 0) >= 4 or getattr(it, "click_only", False)]
            self._pending_tier4 = pending[0].to_dict() if pending else None
            if self._pending_tier4:
                self._state = "tier4"

    def _answer_tier4(self, approve: bool) -> None:
        aid = str((self._pending_tier4 or {}).get("id") or "")
        self._pending_tier4 = None
        if not aid:
            return
        if self.on_approval is not None:
            threading.Thread(target=self.on_approval, args=(aid, approve), daemon=True).start()
            return
        queue = getattr(sys.modules.get("hark.core.approvals"), "APPROVAL_QUEUE", None)
        try:
            if queue is not None:
                sid = "native_overlay"
                issued = queue.issue_proof(aid, session_id=sid, approve=approve)
                queue.answer(aid, approve=approve, source="ui_click", proof=issued["proof"], session_id=sid)
        except Exception:
            pass

    def _run_loop(self) -> None:
        try:
            import tkinter as tk
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.configure(bg=CHROMA_KEY)
            if os.name == "nt":
                root.attributes("-transparentcolor", CHROMA_KEY)
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            with self._lock:
                self._screen = (sw, sh)
                if self._pos == (0, 0):
                    dx, dy, self._dock_side = compute_edge_dock(sw - self.orb_size, int(sh * 0.72), self.orb_size, sw, sh)
                    self._pos = (dx, dy)
            canvas = tk.Canvas(root, width=self.orb_size, height=self.orb_size, bg=CHROMA_KEY, highlightthickness=0, bd=0)
            canvas.pack(fill="both", expand=True)

            def _apply_geom(expanded: bool) -> int:
                w = self.orb_size + (PILL_WIDTH + PILL_GAP if expanded else 0)
                right_exp = expanded and self._dock_side == "right"
                win_x = max(8, min(sw - w - 8, self._pos[0] - (PILL_WIDTH + PILL_GAP) if right_exp else self._pos[0]))
                root.geometry(f"{w}x{self.orb_size}+{win_x}+{self._pos[1]}")
                canvas.config(width=w, height=self.orb_size)
                return (PILL_WIDTH + PILL_GAP) if right_exp else 0

            _apply_geom(False)
            root.update_idletasks()
            if os.name == "nt":
                self._drop_target = _Win32DropTarget(root.winfo_id(), self.handle_drop)
                self._drop_target.attach()
            canvas.bind("<Enter>", lambda _e: setattr(self, "_hovering", True))
            canvas.bind("<Leave>", lambda _e: setattr(self, "_hovering", False))
            canvas.bind("<ButtonPress-1>", lambda e: (setattr(self, "_drag_origin", (e.x_root, e.y_root, self._pos[0], self._pos[1])), setattr(self, "_moved_during_drag", False)))
            canvas.bind("<B1-Motion>", lambda ev: self._on_drag(ev, sw, sh))
            canvas.bind("<ButtonRelease-1>", lambda _ev: self._on_release(canvas, sw, sh))
            t0 = time.monotonic()

            def _tick() -> None:
                if self._stop_event.is_set():
                    root.destroy()
                    return
                now = time.monotonic()
                with self._lock:
                    if self._snap_target is not None:
                        self._pos, self._snap_target = self._snap_target, None
                self._poll_live_state()
                rem, exp = max(0.0, self._ripple_until - now), self._hovering or (self._pending_tier4 is not None)
                self._paint(canvas, _apply_geom(exp), now - t0, exp, rem)
                fps = fps_for_state(self._state, hovering=self._hovering, pending_tier4=self._pending_tier4 is not None, ripple_active=rem > 0)
                root.after(tick_ms_for_fps(fps) or 250, _tick)

            root.after(16, _tick)
            root.mainloop()
        except Exception:
            pass
        finally:
            if self._drop_target is not None:
                self._drop_target.detach()
            self._drop_target = None
            with self._lock:
                self._running = False

    def _on_drag(self, ev: Any, sw: int, sh: int) -> None:
        if not self._drag_origin:
            return
        sx, sy, ox, oy = self._drag_origin
        dx, dy = ev.x_root - sx, ev.y_root - sy
        self._moved_during_drag = self._moved_during_drag or abs(dx) > 4 or abs(dy) > 4
        self._pos = (max(0, min(sw - self.orb_size, ox + dx)), max(0, min(sh - self.orb_size, oy + dy)))

    def _on_release(self, canvas: Any, sw: int, sh: int) -> None:
        if self._moved_during_drag:
            dx, dy, self._dock_side = compute_edge_dock(self._pos[0], self._pos[1], self.orb_size, sw, sh)
            self._pos = (dx, dy)
        else:
            tags = canvas.gettags("current")
            if "btn_approve" in tags or "btn_deny" in tags:
                self._answer_tier4("btn_approve" in tags)
            elif self.on_toggle_call is not None:
                threading.Thread(target=self.on_toggle_call, daemon=True).start()
        self._drag_origin = None

    def _paint(self, canvas: Any, orb_x: int, elapsed: float, expanded: bool, ripple_rem: float) -> None:
        canvas.delete("all")
        s, cx, cy = self.orb_size, orb_x + self.orb_size / 2.0, self.orb_size / 2.0
        fg, bg = _MOOD_COLORS.get(self._state, _MOOD_COLORS["idle"])
        r = (s * 0.36) * (1.0 + 0.045 * math.sin(elapsed * (3.6 if self._state != "idle" else 1.4)))
        if ripple_rem > 0:
            rr = r + (1.0 - ripple_rem / _RIPPLE_DURATION) * (s * 0.16)
            canvas.create_oval(cx - rr, cy - rr, cx + rr, cy + rr, outline="#5eecd4", width=2)
        if self._pending_tier4 is not None:
            tr = r + 5 + 2 * math.sin(elapsed * 4.0)
            canvas.create_oval(cx - tr, cy - tr, cx + tr, cy + tr, outline="#f8c456", width=2)
        canvas.create_oval(cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3, fill="#111319", outline=bg, width=2)
        canvas.create_oval(cx - r * 0.68, cy - r * 0.68, cx + r * 0.68, cy + r * 0.68, fill=fg, outline="")
        if not expanded:
            return
        px0 = 4 if orb_x > 0 else (s + PILL_GAP)
        canvas.create_rectangle(px0, 8, px0 + PILL_WIDTH - 4, s - 8, fill="#14161c", outline="#2d3240", width=1)
        title = self._pending_tier4.get("action", "Tier 4 Lock") if self._pending_tier4 else self._last_step
        detail = self._pending_tier4.get("summary", "Click Approve or Deny") if self._pending_tier4 else self._last_detail
        canvas.create_text(px0 + 10, 22, text=str(title)[:28], fill="#f2f4f8", anchor="w", font=("Segoe UI", 9, "bold"))
        canvas.create_text(px0 + 10, 39, text=str(detail)[:34], fill="#9ba3b2", anchor="w", font=("Segoe UI", 8))
        if self._pending_tier4 is not None:
            for x0, x1, fill, out, label, tag in (
                (px0 + 10, px0 + 88, "#1b5e3c", "#3dd68c", "Approve", "btn_approve"),
                (px0 + 96, px0 + 160, "#5a1e24", "#f16a6a", "Deny", "btn_deny"),
            ):
                canvas.create_rectangle(x0, 48, x1, 63, fill=fill, outline=out, tags=(tag,))
                canvas.create_text((x0 + x1) // 2, 55, text=label, fill="#f2f4f8", font=("Segoe UI", 8, "bold"), tags=(tag,))
        else:
            canvas.create_text(px0 + 10, 55, text="Click orb: Start / Mute", fill="#6cb4ff", anchor="w", font=("Segoe UI", 8))

OVERLAY = FloatingOrbOverlay()
__all__ = ["ACTIVE_FPS", "CHROMA_KEY", "FloatingOrbOverlay", "IDLE_FPS", "ORB_SIZE", "OVERLAY",
           "compute_cursor_anchor", "compute_edge_dock", "fps_for_state", "get_cursor_pos", "tick_ms_for_fps"]
