"""Background-First Native Win32 + Persistent Auto-Sleeping UIA Hands for hark v3."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
import os
import subprocess
import threading
import time
from typing import Any, Callable, Optional

_IS_WIN = os.name == "nt"
_SW_RESTORE, _CF_UNICODETEXT, _GMEM_MOVEABLE = 9, 13, 0x0002
_INPUT_MOUSE, _INPUT_KEYBOARD, _KEYEVENTF_KEYUP = 0, 1, 0x0002
_MOUSE_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
_WHEEL, _HWHEEL, _WHEEL_DELTA, _VK_ESCAPE = 0x0800, 0x01000, 120, 0x1B
_VK_MAP: dict[str, int] = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "meta": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
}

if _IS_WIN:
    _user32, _kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    _UPTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
    class _MI(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _UPTR)]
    class _KI(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", _UPTR)]
    class _HI(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]
    class _IU(ctypes.Union):
        _fields_ = [("mi", _MI), ("ki", _KI), ("hi", _HI)]
    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _IU)]
    _kernel32.GlobalAlloc.argtypes, _kernel32.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], ctypes.c_void_p
    _kernel32.GlobalLock.argtypes, _kernel32.GlobalLock.restype = [ctypes.c_void_p], ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes, _kernel32.GlobalUnlock.restype = [ctypes.c_void_p], wintypes.BOOL
    _user32.GetClipboardData.argtypes, _user32.GetClipboardData.restype = [wintypes.UINT], ctypes.c_void_p
    _user32.SetClipboardData.argtypes, _user32.SetClipboardData.restype = [wintypes.UINT, ctypes.c_void_p], ctypes.c_void_p

def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    return (int(pt.x), int(pt.y)) if (_IS_WIN and _user32.GetCursorPos(ctypes.byref(pt))) else (0, 0)

def is_escape_pressed() -> bool:
    return bool(_user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8000) if _IS_WIN else False

class MouseGuard:
    """Co-Pilot human override guard: yields if the mouse moves >40px or Escape is pressed.

    The yield is a window, not a latch: once the human stops moving for ``quiet_ms`` the guard
    takes the wheel back, otherwise one mouse move would disable every later coordinate click.
    """
    def __init__(self, threshold_px: int = 40, *, quiet_ms: int = 1500,
                 cursor_provider: Optional[Callable[[], tuple[int, int]]] = None,
                 escape_provider: Optional[Callable[[], bool]] = None,
                 clock: Optional[Callable[[], float]] = None) -> None:
        self.threshold_px = max(5, int(threshold_px))
        self._cursor_fn = cursor_provider or get_cursor_pos
        self._escape_fn = escape_provider or is_escape_pressed
        self._clock = clock or time.monotonic
        self._quiet_s = max(0.2, int(quiet_ms) / 1000.0)
        self._yielded_at = 0.0
        self._expected: tuple[int, int] = self._cursor_fn()
        self.yielded, self.reason = False, ""
    def expect(self, x: int, y: int) -> None:
        self._expected = (int(x), int(y))
    def check(self) -> bool:
        if self.yielded and (self._clock() - self._yielded_at) > self._quiet_s:
            self.resume()
        if self.yielded:
            return False
        if self._escape_fn():
            self.yielded, self.reason, self._yielded_at = True, "escape_pressed", self._clock()
            return False
        cx, cy = self._cursor_fn()
        ex, ey = self._expected
        if math.hypot(cx - ex, cy - ey) > self.threshold_px:
            self.yielded, self._yielded_at = True, self._clock()
            self.reason = f"mouse_moved ({cx},{cy} vs expected {ex},{ey})"
            return False
        return True
    def resume(self, *, sync_cursor: bool = True) -> None:
        self.yielded, self.reason = False, ""
        if sync_cursor:
            self._expected = self._cursor_fn()

def _send_inputs(items: list[Any]) -> int:
    return int(_user32.SendInput(len(items), (_INPUT * len(items))(*items), ctypes.sizeof(_INPUT)))

def _win_err() -> dict[str, Any]:
    return {"error": "Desktop Win32 automation is only available on Windows."}

def list_windows(include_empty: bool = False) -> dict[str, Any]:
    """Enumerate visible top-level windows via pure Win32 ctypes (<10ms)."""
    if not _IS_WIN:
        return {"windows": [], "count": 0, "note": "Windows-only"}
    wins: list[dict[str, Any]] = []
    cb_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd: int, _lp: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0 and not include_empty:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value.strip()
        if not title and not include_empty:
            return True
        r, pid = wintypes.RECT(), wintypes.DWORD(0)
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        wins.append({"hwnd": int(hwnd), "title": title, "pid": int(pid.value),
                     "rect": [int(r.left), int(r.top), int(r.right), int(r.bottom)]})
        return True
    _user32.EnumWindows(cb_t(_cb), 0)
    return {"windows": wins, "count": len(wins)}

def focus_window(title_query: str) -> dict[str, Any]:
    if not _IS_WIN:
        return _win_err()
    q = str(title_query or "").strip().lower()
    if not q:
        return {"error": "title_query is required."}
    wins = list_windows().get("windows", [])
    hit = next((w for pred in (lambda t: t == q, lambda t: t.startswith(q), lambda t: q in t)
                for w in wins if pred(w["title"].lower())), None)
    if not hit:
        return {"error": f"No visible window matched '{title_query}'."}
    hwnd = int(hit["hwnd"])
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
    _user32.SetForegroundWindow(hwnd)
    return {"status": "focused", "hwnd": hwnd, "title": hit["title"], "rect": hit["rect"]}

def desktop_scroll(direction: str = "down", amount: int = 3,
                   x: Optional[int] = None, y: Optional[int] = None) -> dict[str, Any]:
    if not _IS_WIN:
        return _win_err()
    if x is not None and y is not None:
        _user32.SetCursorPos(int(x), int(y))
    d, clicks = str(direction or "down").strip().lower(), max(1, min(int(amount), 30))
    if d not in ("up", "down", "left", "right"):
        return {"error": f"Invalid direction '{direction}'."}
    flag = _WHEEL if d in ("up", "down") else _HWHEEL
    delta = clicks * _WHEEL_DELTA * (1 if d in ("up", "right") else -1)
    _send_inputs([_INPUT(type=_INPUT_MOUSE, u=_IU(mi=_MI(mouseData=delta & 0xFFFFFFFF, dwFlags=flag)))])
    return {"status": "scrolled", "direction": d, "amount": clicks}

def desktop_click_point(x: int, y: int, button: str = "left", clicks: int = 1,
                        guard: Optional[MouseGuard] = None) -> dict[str, Any]:
    if not _IS_WIN:
        return _win_err()
    if guard is not None and not guard.check():
        return {"status": "yielded", "reason": guard.reason}
    btn = str(button or "left").strip().lower()
    pair = _MOUSE_FLAGS.get(btn)
    if not pair:
        return {"error": f"Unsupported button '{button}'."}
    _user32.SetCursorPos(int(x), int(y))
    if guard is not None:
        guard.expect(int(x), int(y))
    count = max(1, min(int(clicks), 3))
    for _ in range(count):
        _send_inputs([_INPUT(type=_INPUT_MOUSE, u=_IU(mi=_MI(dwFlags=pair[0]))),
                      _INPUT(type=_INPUT_MOUSE, u=_IU(mi=_MI(dwFlags=pair[1])))])
    return {"status": "clicked", "x": int(x), "y": int(y), "button": btn, "clicks": count}

def desktop_drag(x1: int, y1: int, x2: int, y2: int, *, steps: int = 10,
                 duration: float = 0.12, guard: Optional[MouseGuard] = None) -> dict[str, Any]:
    if not _IS_WIN:
        return _win_err()
    if guard is not None and not guard.check():
        return {"status": "yielded", "reason": guard.reason}
    _user32.SetCursorPos(int(x1), int(y1))
    if guard is not None:
        guard.expect(int(x1), int(y1))
    down, up = _MOUSE_FLAGS["left"]
    _send_inputs([_INPUT(type=_INPUT_MOUSE, u=_IU(mi=_MI(dwFlags=down)))])
    n, pause, yielded = max(2, min(int(steps), 40)), max(0.0, float(duration)), False
    for i in range(1, n + 1):
        if guard is not None and not guard.check():
            yielded = True
            break
        nx, ny = int(round(x1 + (x2 - x1) * (i / n))), int(round(y1 + (y2 - y1) * (i / n)))
        _user32.SetCursorPos(nx, ny)
        if guard is not None:
            guard.expect(nx, ny)
        if pause > 0:
            time.sleep(pause / n)
    _send_inputs([_INPUT(type=_INPUT_MOUSE, u=_IU(mi=_MI(dwFlags=up)))])
    return {"status": "yielded", "reason": guard.reason} if (yielded and guard) else {"status": "dragged", "from": [int(x1), int(y1)], "to": [int(x2), int(y2)]}

def _clipboard_get_text() -> Optional[str]:
    if not _IS_WIN or not _user32.OpenClipboard(None):
        return None
    try:
        h = _user32.GetClipboardData(_CF_UNICODETEXT)
        ptr = _kernel32.GlobalLock(h) if h else None
        if not ptr: return None
        try: return ctypes.wstring_at(ptr)
        finally: _kernel32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()

def _clipboard_set_text(text: str) -> bool:
    if not _IS_WIN or not _user32.OpenClipboard(None):
        return False
    try:
        _user32.EmptyClipboard()
        data = (text + "\x00").encode("utf-16-le")
        hmem = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        ptr = _kernel32.GlobalLock(hmem) if hmem else None
        if not ptr: return False
        try: ctypes.memmove(ptr, data, len(data))
        finally: _kernel32.GlobalUnlock(hmem)
        return bool(_user32.SetClipboardData(_CF_UNICODETEXT, hmem))
    finally:
        _user32.CloseClipboard()

def parse_hotkey(keys: str) -> list[int]:
    parts = [p.strip().lower() for p in str(keys or "").split("+") if p.strip()]
    if not parts: raise ValueError("Hotkey string is empty.")
    if bad := [p for p in parts if p not in _VK_MAP]: raise ValueError(f"Unknown key name: '{bad[0]}'")
    return [_VK_MAP[p] for p in parts]

def desktop_hotkey(keys: str) -> dict[str, Any]:
    if not _IS_WIN: return _win_err()
    try: codes = parse_hotkey(keys)
    except ValueError as exc: return {"error": str(exc)}
    _send_inputs([_INPUT(type=_INPUT_KEYBOARD, u=_IU(ki=_KI(wVk=vk))) for vk in codes]
                 + [_INPUT(type=_INPUT_KEYBOARD, u=_IU(ki=_KI(wVk=vk, dwFlags=_KEYEVENTF_KEYUP))) for vk in reversed(codes)])
    return {"status": "sent", "keys": keys, "vk_codes": codes}

def desktop_type(text: str, *, restore_delay_s: float = 0.08) -> dict[str, Any]:
    """Clipboard-preserving Unicode paste for clean Thai + English typing."""
    if not _IS_WIN: return _win_err()
    payload = str(text or "")
    if not payload: return {"error": "Text is required."}
    saved = _clipboard_get_text()
    if not _clipboard_set_text(payload): return {"error": "Could not open Windows clipboard."}
    try:
        desktop_hotkey("ctrl+v")
        if restore_delay_s > 0: time.sleep(restore_delay_s)
    finally:
        if saved is not None: _clipboard_set_text(saved)
    return {"status": "typed", "chars": len(payload), "clipboard_restored": saved is not None}

_UIA_WORKER_PS = (
    "[Console]::InputEncoding=[Text.UTF8Encoding]::new($false);[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
    "$OutputEncoding=[Text.UTF8Encoding]::new($false);Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes;"
    "Add-Type 'using System;using System.Runtime.InteropServices;public static class HarkUia{[DllImport(\"user32.dll\")]public static extern IntPtr GetForegroundWindow();}';"
    "while(($ln=[Console]::In.ReadLine()) -ne $null){if([string]::IsNullOrWhiteSpace($ln)){continue}"
    "try{$q=$ln|ConvertFrom-Json;$h=if($q.hwnd){[IntPtr][int64]$q.hwnd}else{[HarkUia]::GetForegroundWindow()};"
    "if($h -eq [IntPtr]::Zero){(@{ok=$false;error='no window'}|ConvertTo-Json -Compress);continue}"
    "$all=[Windows.Automation.AutomationElement]::FromHandle($h).FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition);"
    "if($q.op -eq 'inspect'){$lim=if($q.limit){[int]$q.limit}else{40};$out=New-Object Collections.Generic.List[object];"
    "foreach($e in $all){if($out.Count -ge $lim){break}try{$c=$e.Current;if($c.IsOffscreen -or $c.IsPassword){continue}"
    "$nm=([string]$c.Name).Trim();if(-not $nm){continue};$rl=$c.ControlType.ProgrammaticName -replace '^ControlType\\.','';"
    "$out.Add([pscustomobject]@{role=$rl;name=$nm.Substring(0,[Math]::Min($nm.Length,120));id=[string]$c.AutomationId})}catch{}}"
    "$arr=$out.ToArray();(ConvertTo-Json -InputObject @{ok=$true;hwnd=[int64]$h;elements=$arr} -Compress -Depth 4)}"
    "else{$w=[string]$q.name;$rf=[string]$q.role;$id=[string]$q.id;$exact=New-Object Collections.Generic.List[object];$prefix=New-Object Collections.Generic.List[object];$loose=New-Object Collections.Generic.List[object];"
    "foreach($e in $all){try{$c=$e.Current;if($c.IsOffscreen -or $c.IsPassword){continue}"
    "$rl=$c.ControlType.ProgrammaticName -replace '^ControlType\\.','';if($rf -and $rl -ne $rf){continue}"
    "$nm=([string]$c.Name).Trim();if(-not $nm){continue}"
    "if($id -and [string]$c.AutomationId -eq $id){$exact.Add($e)}elseif([string]::Equals($nm,$w,[StringComparison]::OrdinalIgnoreCase)){$exact.Add($e)}elseif($nm.StartsWith($w,[StringComparison]::OrdinalIgnoreCase)){$prefix.Add($e)}elseif($nm.IndexOf($w,[StringComparison]::OrdinalIgnoreCase) -ge 0){$loose.Add($e)}}catch{}}"
    "$hit=$null;foreach($bucket in @($exact,$prefix,$loose)){if($bucket.Count -gt 0){$hit=$bucket[0];break}}"
    "if($null -eq $hit){(@{ok=$false;error=\"not found: $w\"}|ConvertTo-Json -Compress);continue}"
    "if($q.op -eq 'invoke'){$hitName=[string]$hit.Current.Name;$hitId=[string]$hit.Current.AutomationId;try{$hit.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke();$via='InvokePattern'}"
    "catch{$hit.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select();$via='SelectionItemPattern'}"
    "(@{ok=$true;via=$via;hwnd=[int64]$h;name=$hitName;id=$hitId}|ConvertTo-Json -Compress)}"
    "elseif($q.op -eq 'set_value'){$hit.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue([string]$q.value);"
    "(@{ok=$true;via='ValuePattern';hwnd=[int64]$h;name=[string]$hit.Current.Name}|ConvertTo-Json -Compress)}"
    "else{(@{ok=$false;error='unknown op'}|ConvertTo-Json -Compress)}}}catch{(@{ok=$false;error=$_.Exception.Message}|ConvertTo-Json -Compress)}}"
)

def verify_uia_diff(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    b_set = {(str(e.get("role", "")), str(e.get("name", ""))) for e in before}
    a_set = {(str(e.get("role", "")), str(e.get("name", ""))) for e in after}
    return {"changed": b_set != a_set,
            "added": [{"role": r, "name": n} for r, n in sorted(a_set - b_set)],
            "removed": [{"role": r, "name": n} for r, n in sorted(b_set - a_set)]}

class _UiaWorker:
    """Lazy-spawned persistent PowerShell UIA worker that auto-terminates after 60s idle."""
    def __init__(self, idle_timeout_s: float = 60.0, *, proc_factory: Optional[Callable[[], Any]] = None) -> None:
        self.idle_timeout_s = max(0.05, float(idle_timeout_s))
        self._proc_factory, self._proc, self._lock, self._last_used = proc_factory, None, threading.Lock(), 0.0
        self._reaper: Optional[threading.Thread] = None
    def _spawn_locked(self) -> Any:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if self._proc_factory is not None:
            self._proc = self._proc_factory()
        elif not _IS_WIN:
            raise RuntimeError("UIA worker requires Windows.")
        else:
            self._proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _UIA_WORKER_PS],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", bufsize=1)
        self._last_used = time.monotonic()
        if self._reaper is None or not self._reaper.is_alive():
            self._reaper = threading.Thread(target=self._idle_loop, daemon=True)
            self._reaper.start()
        return self._proc
    def _idle_loop(self) -> None:
        while True:
            time.sleep(min(2.0, self.idle_timeout_s / 3.0))
            with self._lock:
                if self._proc is None:
                    return
                if time.monotonic() - self._last_used >= self.idle_timeout_s:
                    self._stop_locked(); return
    def _stop_locked(self) -> None:
        proc, self._proc = self._proc, None
        for fn in ((lambda: proc.stdin and proc.stdin.close()), getattr(proc, "terminate", lambda: None)) if proc else ():
            try: fn()
            except Exception: pass
    def close(self) -> None:
        with self._lock: self._stop_locked()
    @property
    def is_running(self) -> bool:
        with self._lock: return self._proc is not None and self._proc.poll() is None
    def request(self, payload: dict[str, Any], timeout_s: float = 20.0) -> dict[str, Any]:
        with self._lock:
            try:
                proc = self._spawn_locked()
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n"); proc.stdin.flush()
                box: list[str] = []
                reader = threading.Thread(target=lambda: box.append(proc.stdout.readline()), daemon=True)
                reader.start()
                reader.join(timeout_s)
                if reader.is_alive() or not box or not box[0]:
                    # A hung PowerShell would block every later call while holding this lock.
                    self._stop_locked()
                    return {"ok": False, "error": f"UIA worker did not answer within {timeout_s:.0f}s; it was restarted."}
                line, self._last_used = box[0], time.monotonic()
            except Exception as exc:
                self._stop_locked(); return {"ok": False, "error": f"UIA worker failed: {exc}"}
        try: return json.loads(line)
        except ValueError: return {"ok": False, "error": line.strip()[:300]}
    def inspect(self, hwnd: Optional[int] = None, limit: int = 40) -> dict[str, Any]:
        return self.request({"op": "inspect", "hwnd": hwnd, "limit": limit})
    def _act(self, payload: dict[str, Any], hwnd: Optional[int], verify: bool) -> dict[str, Any]:
        before = self.inspect(hwnd).get("elements", []) if verify else []
        res = self.request(payload)
        if verify and res.get("ok"):
            res["verification"] = verify_uia_diff(before, self.inspect(hwnd).get("elements", []))
        return res
    def invoke(self, hwnd: Optional[int], name: str, role: str = "", *, verify: bool = False,
               element_id: str = "") -> dict[str, Any]:
        return self._act({"op": "invoke", "hwnd": hwnd, "name": name, "role": role, "id": element_id}, hwnd, verify)
    def set_value(self, hwnd: Optional[int], name: str, value: str, role: str = "", *, verify: bool = False) -> dict[str, Any]:
        return self._act({"op": "set_value", "hwnd": hwnd, "name": name, "value": value, "role": role}, hwnd, verify)


def active_window() -> dict[str, Any]:
    """Return lightweight foreground window info ``{process, title, hwnd}`` via native Win32."""
    if not _IS_WIN:
        return {"process": "", "title": "", "hwnd": 0}
    try:
        hwnd = int(_user32.GetForegroundWindow() or 0)
        if not hwnd:
            return {"process": "", "title": "", "hwnd": 0}
        length = int(_user32.GetWindowTextLengthW(hwnd) or 0)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(min(length + 1, 512))
            _user32.GetWindowTextW(hwnd, buf, len(buf))
            title = buf.value.strip()
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = _kernel32.OpenProcess(0x1000, False, pid.value)
            if handle:
                try:
                    pbuf = ctypes.create_unicode_buffer(512)
                    size = wintypes.DWORD(len(pbuf))
                    if _kernel32.QueryFullProcessImageNameW(handle, 0, pbuf, ctypes.byref(size)):
                        proc_name = os.path.basename(pbuf.value)
                finally:
                    _kernel32.CloseHandle(handle)
        return {"process": proc_name, "title": title, "hwnd": hwnd}
    except Exception:
        return {"process": "", "title": "", "hwnd": 0}
