"""Zero-dependency Windows global hotkey listener + remote CommandBus for hark standalone.

Default bindings (non-intrusive, do not collide with Windows Alt+Space window menu):
  - ``alt+shift+h`` -> ``toggle_call`` (start or end a voice call from any window)
  - ``alt+shift+m`` -> ``toggle_mute`` (mute or unmute microphone from any window)

Uses Win32 ``RegisterHotKey`` + ``GetMessageW`` on a daemon thread (zero third-party deps).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# Win32 RegisterHotKey modifier bitmasks
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MOD_MAP = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
}

_SPECIAL_VK = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

VALID_COMMANDS = frozenset({
    "toggle_call",
    "toggle_mute",
    "start_call",
    "stop_call",
    "toggle_dictate",
    "toggle_translate",
})


def parse_hotkey(spec: str) -> tuple[int, int]:
    """Parse a combo like 'alt+shift+h' or 'ctrl+alt+space' into (modifiers, vk_code)."""
    parts = [p.strip().lower() for p in str(spec or "").split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"Hotkey '{spec}' must include at least one modifier and one key (e.g. 'alt+shift+h').")
    mods = MOD_NOREPEAT
    key_token = parts[-1]
    for mod in parts[:-1]:
        if mod not in _MOD_MAP:
            raise ValueError(f"Unknown modifier '{mod}' in hotkey '{spec}'.")
        mods |= _MOD_MAP[mod]
    if key_token in _SPECIAL_VK:
        vk = _SPECIAL_VK[key_token]
    elif len(key_token) == 1 and key_token.isalnum():
        vk = ord(key_token.upper())
    else:
        raise ValueError(f"Unsupported key '{key_token}' in hotkey '{spec}'.")
    return mods, vk


class CommandBus:
    """Thread-safe monotonic queue bridging global hotkeys/CLI to the Voice Console UI."""

    def __init__(self, cap: int = 64) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._events: list[dict[str, Any]] = []
        self._cap = max(8, cap)

    def push(self, action: str, source: str = "hotkey") -> dict[str, Any]:
        action = str(action or "").strip().lower()
        if action not in VALID_COMMANDS:
            raise ValueError(f"Unknown command '{action}'. Valid: {', '.join(sorted(VALID_COMMANDS))}.")
        with self._lock:
            self._seq += 1
            item = {"seq": self._seq, "action": action, "source": source, "ts": round(time.time(), 3)}
            self._events.append(item)
            if len(self._events) > self._cap:
                self._events = self._events[-self._cap:]
            return item

    def poll(self, since: int = 0) -> tuple[int, list[dict[str, Any]]]:
        with self._lock:
            items = [e for e in self._events if e["seq"] > since]
            return self._seq, items


class GlobalHotkeyListener:
    """Registers Win32 global hotkeys on a background daemon thread."""

    def __init__(
        self,
        bindings: dict[str, str],
        on_action: Callable[[str], None],
    ) -> None:
        self._bindings = dict(bindings)
        self._on_action = on_action
        self._thread: Optional[threading.Thread] = None
        self._thread_id: int = 0
        self._ready = threading.Event()
        self.registered: dict[str, str] = {}

    def start(self) -> dict[str, str]:
        if os.name != "nt":
            return {}
        if self._thread and self._thread.is_alive():
            return dict(self.registered)
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="hark-hotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return dict(self.registered)

    def stop(self) -> None:
        if os.name == "nt" and self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())
        id_to_action: dict[int, str] = {}
        try:
            for idx, (action, spec) in enumerate(self._bindings.items(), start=1):
                try:
                    mods, vk = parse_hotkey(spec)
                except ValueError as exc:
                    logger.warning("hark_hotkey: %s", exc)
                    continue
                if user32.RegisterHotKey(None, idx, mods, vk):
                    id_to_action[idx] = action
                    self.registered[action] = spec
                else:
                    logger.warning("hark_hotkey: could not register %s (%s) — already in use?", spec, action)
            self._ready.set()
            if not id_to_action:
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    act = id_to_action.get(int(msg.wParam))
                    if act:
                        try:
                            self._on_action(act)
                        except Exception as exc:
                            logger.debug("hark_hotkey: action %s failed (%s)", act, exc)
        finally:
            for hk_id in id_to_action:
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
            self._ready.set()
