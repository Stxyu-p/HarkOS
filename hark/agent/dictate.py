"""hark Dictate (OpenWhispr-Plus Speech-to-Text & Cursor Auto-Paste Engine).

Native Windows mic capture via winmm.mciSendStringW (zero pip deps, <30ms),
personal Thai/Eng dictionary, 4 modes (smart, verbatim, translate_en, rewrite),
clipboard-preserving SendInput paste (Ctrl+V / Ctrl+Shift+V for terminals),
and Unicode-searchable history.
"""

from __future__ import annotations

import base64, ctypes, datetime as _dt, json, os, queue, re, tempfile, threading, time, urllib.request, uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Optional

from .continuity import score_unicode_match

TRANSCRIBE_LADDER: tuple[str, ...] = ("gemini-3.5-transcribe", "gemini-3.5-flash-lite")
VALID_MODES = frozenset({"smart", "verbatim", "translate_en", "rewrite"})
_TERMINAL_HINTS = ("windows terminal", "powershell", "pwsh", "command prompt", "cmd.exe", "wt.exe", "wezterm", "alacritty", "kitty", "mintty", "wsl", "bash")
_THAI_FILLERS = re.compile(r"(?:^|\s)(?:เอ่อ+|อ่า+|อืม+|แบบว่า|คือแบบ|นะเอ่อ)(?=\s|$)", re.UNICODE)
_EN_FILLERS = re.compile(r"\b(?:um+|uh+|er+|ah+)\b[, ]*", re.IGNORECASE)
_CORRECTION_MARKERS = ("เอ้ย ไม่ใช่", "อ้าว ไม่ใช่", "ไม่ใช่สิ", "ไม่ๆ", "no wait", "actually no", "i mean")
CF_UNICODETEXT, GMEM_MOVEABLE, INPUT_KEYBOARD, KEYEVENTF_KEYUP = 13, 0x0002, 1, 0x0002
VK_CONTROL, VK_SHIFT, VK_C, VK_V = 0x11, 0x10, 0x43, 0x56
_now_iso = lambda: _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")  # noqa: E731
def _default_base_dir() -> Path:
    from hark.core.paths import resolve_user_paths
    return resolve_user_paths().root
is_terminal_window = lambda active_window: any(h in str(active_window or "").casefold() for h in _TERMINAL_HINTS)  # noqa: E731


def _win32_mci_send(command: str) -> tuple[int, str]:
    if os.name != "nt":
        raise RuntimeError("WinMicRecorder requires Windows (winmm.mciSendStringW)")
    buf = ctypes.create_unicode_buffer(256)
    rc = int(ctypes.windll.winmm.mciSendStringW(command, buf, len(buf), 0))
    if rc != 0 and not buf.value:
        err_buf = ctypes.create_unicode_buffer(256)
        if ctypes.windll.winmm.mciGetErrorStringW(rc, err_buf, len(err_buf)):
            return rc, err_buf.value
    return rc, buf.value


class WinMicRecorder:
    """Zero-dependency Windows default mic recorder via winmm.mciSendStringW.

    Win32 MCI aliases are thread-affine: all MCI calls for an alias must run on
    the same OS thread. When using the real Win32 backend, commands are marshaled
    to one persistent daemon thread so hotkey threads and FastAPI worker threads
    never hit MCIERR_INVALID_DEVICE_NAME (rc=263).
    """

    def __init__(self, alias: str = "harkmic", mci_send: Optional[Callable[[str], tuple[int, str]]] = None) -> None:
        self.alias = re.sub(r"[^a-zA-Z0-9_]", "", alias) or "harkmic"
        self._custom_mci = mci_send is not None
        self._raw_mci = mci_send or _win32_mci_send
        self._mci_q: queue.Queue[tuple[str, queue.Queue[tuple[int, str]]]] = queue.Queue()
        self._mci_thread: Optional[threading.Thread] = None
        self._mci_lock = threading.Lock()
        self._recording, self._output_path, self._started_at = False, None, 0.0

    def _mci_worker(self) -> None:
        while True:
            cmd, reply_q = self._mci_q.get()
            try:
                res = self._raw_mci(cmd)
            except Exception as exc:
                res = (-1, str(exc))
            reply_q.put(res)

    def _mci(self, command: str) -> tuple[int, str]:
        if self._custom_mci:
            return self._raw_mci(command)
        with self._mci_lock:
            if self._mci_thread is None or not self._mci_thread.is_alive():
                self._mci_thread = threading.Thread(target=self._mci_worker, name="hark-mci-worker", daemon=True)
                self._mci_thread.start()
        reply_q: queue.Queue[tuple[int, str]] = queue.Queue(maxsize=1)
        self._mci_q.put((command, reply_q))
        return reply_q.get(timeout=15.0)

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start(self, output_path: Optional[Path | str] = None) -> Path:
        if output_path:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
        else:
            fd, raw = tempfile.mkstemp(prefix="hark_dictate_", suffix=".wav")
            os.close(fd)
            out = Path(raw)
        self._output_path = out
        self._mci(f"close {self.alias}")
        rc, msg = self._mci(f"open new type waveaudio alias {self.alias}")
        if rc != 0:
            raise RuntimeError(f"MCI open failed (rc={rc}): {msg}")
        self._mci(f"set {self.alias} time format ms bitspersample 16 channels 1 samplespersec 16000")
        rc, msg = self._mci(f"record {self.alias}")
        if rc != 0:
            self._mci(f"close {self.alias}")
            raise RuntimeError(f"MCI record failed (rc={rc}): {msg}")
        self._recording, self._started_at = True, time.monotonic()
        return out

    def stop(self) -> tuple[Path, int]:
        if not self._recording or self._output_path is None:
            raise RuntimeError("WinMicRecorder is not currently recording")
        dur_ms, out = int((time.monotonic() - self._started_at) * 1000), self._output_path
        try:
            self._mci(f"stop {self.alias}")
            rc, msg = self._mci(f'save {self.alias} "{out}"')
            if rc != 0:
                raise RuntimeError(f"MCI save failed (rc={rc}): {msg}")
        finally:
            self._mci(f"close {self.alias}")
            self._recording = False
        return out, dur_ms

    def cancel(self) -> None:
        try:
            self._mci(f"stop {self.alias}")
            self._mci(f"close {self.alias}")
        finally:
            self._recording = False
            if self._output_path and self._output_path.exists():
                self._output_path.unlink(missing_ok=True)


class _Win32Clipboard:
    """Safe CF_UNICODETEXT clipboard get/set with retry on transient lock."""

    def _open(self) -> bool:
        for _ in range(10):
            if ctypes.windll.user32.OpenClipboard(None):
                return True
            time.sleep(0.01)
        return False

    def get_text(self) -> Optional[str]:
        if os.name != "nt" or not self._open():
            return None
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        try:
            h = u32.GetClipboardData(CF_UNICODETEXT) if u32.IsClipboardFormatAvailable(CF_UNICODETEXT) else None
            ptr = k32.GlobalLock(h) if h else None
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                k32.GlobalUnlock(h)
        finally:
            u32.CloseClipboard()

    def set_text(self, text: Optional[str]) -> None:
        if os.name != "nt":
            return
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        if not self._open():
            raise RuntimeError("Could not open Windows clipboard")
        try:
            u32.EmptyClipboard()
            if text is None:
                return
            buf = ctypes.create_unicode_buffer(text)
            hmem = k32.GlobalAlloc(GMEM_MOVEABLE, ctypes.sizeof(buf))
            ptr = k32.GlobalLock(hmem) if hmem else None
            if not ptr:
                if hmem:
                    k32.GlobalFree(hmem)
                raise MemoryError("Clipboard GlobalAlloc/GlobalLock failed")
            ctypes.memmove(ptr, buf, ctypes.sizeof(buf))
            k32.GlobalUnlock(hmem)
            if not u32.SetClipboardData(CF_UNICODETEXT, hmem):
                k32.GlobalFree(hmem)
                raise RuntimeError("SetClipboardData failed")
        finally:
            u32.CloseClipboard()


def _win32_send_combo(vk_codes: tuple[int, ...]) -> None:
    if os.name != "nt":
        return

    class _KI(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _IU(ctypes.Union):
        _fields_ = [("ki", _KI), ("_pad", ctypes.c_byte * 32)]

    class _IN(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _IU)]

    evs = [_IN(type=INPUT_KEYBOARD, union=_IU(ki=_KI(wVk=v))) for v in vk_codes]
    evs += [_IN(type=INPUT_KEYBOARD, union=_IU(ki=_KI(wVk=v, dwFlags=KEYEVENTF_KEYUP))) for v in reversed(vk_codes)]
    arr = (_IN * len(evs))(*evs)
    ctypes.windll.user32.SendInput(len(evs), ctypes.byref(arr), ctypes.sizeof(_IN))


def paste_at_cursor(text: str, active_window: str = "", *, delay_ms: int = 120,
                    clipboard: Any = None, sender: Optional[Callable[[tuple[int, ...]], None]] = None,
                    restore: bool = True) -> dict[str, Any]:
    """Auto-paste: Ctrl+Shift+V for terminals, Ctrl+V otherwise. Restores the clipboard unless restore=False."""
    cb, send = clipboard or _Win32Clipboard(), sender or _win32_send_combo
    combo = (VK_CONTROL, VK_SHIFT, VK_V) if is_terminal_window(active_window) else (VK_CONTROL, VK_V)
    original = cb.get_text()
    try:
        cb.set_text(text)
        send(combo)
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
    finally:
        if restore:
            cb.set_text(original)
    return {"pasted": True, "combo": "ctrl+shift+v" if len(combo) == 3 else "ctrl+v", "chars": len(text), "clipboard_restored": bool(restore)}


def read_selection(*, delay_ms: int = 80, clipboard: Any = None,
                   sender: Optional[Callable[[tuple[int, ...]], None]] = None) -> str:
    """Read highlighted selection via Ctrl+C while preserving clipboard contents."""
    cb, send = clipboard or _Win32Clipboard(), sender or _win32_send_combo
    original = cb.get_text()
    try:
        cb.set_text("")
        send((VK_CONTROL, VK_C))
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        return str(cb.get_text() or "")
    finally:
        cb.set_text(original)


class DictateDictionary:
    """Loads/saves ~/.hark/dictionary.json and applies phonetic canonicalization."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path, self._lock = Path(path) if path else (_default_base_dir() / "dictionary.json"), threading.Lock()

    def load(self) -> dict[str, Any]:
        base: dict[str, Any] = {"terms": [], "phonetic_map": {}, "aliases": {}}
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    base.update(data)
            except (OSError, ValueError):
                pass
        return base

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def add_term(self, spoken: str, canonical: str) -> dict[str, Any]:
        sp, ca = str(spoken or "").strip(), str(canonical or "").strip()
        with self._lock:
            data = self.load()
            if ca and ca not in data["terms"]:
                data["terms"].append(ca)
            if sp and ca:
                data["phonetic_map"][sp] = ca
            self.save(data)
            return data

    def apply(self, text: str) -> str:
        out, pmap = str(text or ""), self.load().get("phonetic_map") or {}
        for spoken in sorted(pmap.keys(), key=len, reverse=True):
            canon = str(pmap[spoken])
            if spoken and canon:
                out = re.sub(rf"(?i)\b{re.escape(spoken)}\b", canon, out) if spoken.isascii() else out.replace(spoken, canon)
        return out


def clean_smart_text(text: str, active_window: str = "") -> str:
    """Deterministic cleanup for Thai/English fillers and self-corrections."""
    out = str(text or "").strip()
    for marker in _CORRECTION_MARKERS:
        m = re.search(re.escape(marker), out, flags=re.IGNORECASE)
        if m and out[m.end() :].strip(" ,:-"):
            out = out[m.end() :].strip(" ,:-")
    return re.sub(r"\s{2,}", " ", _EN_FILLERS.sub("", _THAI_FILLERS.sub(" ", out))).strip()


class DictateEngine:
    """End-to-end Dictate engine: record -> transcribe -> transform -> paste -> history."""

    def __init__(
        self, base_dir: Optional[Path] = None, *, recorder: Optional[WinMicRecorder] = None,
        transcribe_fn: Optional[Callable[[Path, tuple[str, ...]], str]] = None,
        llm_fn: Optional[Callable[[str, str], str]] = None,
        clipboard: Any = None, sender: Optional[Callable[[tuple[int, ...]], None]] = None,
    ) -> None:
        self.base_dir = Path(base_dir) if base_dir else _default_base_dir()
        self.dictionary = DictateDictionary(self.base_dir / "dictionary.json")
        self.history_path = self.base_dir / "dictate_history.jsonl"
        self.recorder = recorder or WinMicRecorder()
        self._transcribe_fn, self._llm_fn, self._clipboard, self._sender = transcribe_fn, llm_fn, clipboard, sender
        self._lock = threading.Lock()

    def transcribe_audio(self, wav_path: Path, ladder: tuple[str, ...] = TRANSCRIBE_LADDER) -> str:
        if self._transcribe_fn is not None:
            return str(self._transcribe_fn(wav_path, ladder) or "").strip()
        audio_b64 = base64.b64encode(Path(wav_path).read_bytes()).decode("ascii")
        try:
            from ..llm import pool as _pool
            keys = _pool.load_pool_keys()
        except Exception:
            keys = [k for k in (os.environ.get("GEMINI_API_KEY", "").strip(),) if k]
        if not keys:
            raise RuntimeError("No Gemini API key available for audio transcription")
        last_err: Optional[Exception] = None
        try:
            from hark.llm.models import MODEL_REGISTRY
        except Exception:
            MODEL_REGISTRY = None
        if ladder == TRANSCRIBE_LADDER and MODEL_REGISTRY is not None:
            reg_ladder = MODEL_REGISTRY.ladder_for("dictate_batch")
            if reg_ladder:
                ladder = reg_ladder
        body = json.dumps({"contents": [{"parts": [{"text": "Transcribe audio accurately in original Thai/English."},
                                                   {"inline_data": {"mime_type": "audio/wav", "data": audio_b64}}]}]}).encode("utf-8")
        for model in ladder:
            for api_key in keys:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        raw_resp = json.loads(resp.read().decode("utf-8"))
                    parts = raw_resp["candidates"][0]["content"]["parts"]
                    usage_meta = raw_resp.get("usageMetadata") or {}
                    tok = int(usage_meta.get("totalTokenCount") or 0)
                    if MODEL_REGISTRY is not None:
                        MODEL_REGISTRY.record_usage(model, subsystem="dictate_batch", ok=True, tokens=tok)
                    return "".join(str(p.get("text") or "") for p in parts).strip()
                except Exception as exc:
                    last_err = exc
                    if MODEL_REGISTRY is not None:
                        MODEL_REGISTRY.record_usage(
                            model, subsystem="dictate_batch", ok=False,
                            rate_limited=("429" in str(exc)),
                        )
        raise RuntimeError(f"Transcription failed across {ladder}: {last_err}")

    def process_text(self, raw_text: str, *, mode: str = "smart", active_window: str = "",
                     auto_paste: bool = False, delay_ms: int = 120, duration_ms: int = 0,
                     already_translated: bool = False, source_text: str = "",
                     restore_clipboard: bool = True) -> dict[str, Any]:
        mode = str(mode or "smart").strip().lower()
        if mode not in VALID_MODES:
            raise ValueError(f"Unsupported dictate mode '{mode}'. Valid: {sorted(VALID_MODES)}")
        norm, selection = self.dictionary.apply(raw_text), ""
        if mode == "verbatim":
            final_text = norm.strip()
        elif mode == "smart":
            cleaned = clean_smart_text(norm, active_window=active_window)
            final_text = self.dictionary.apply(self._llm_fn(f"Clean dictation for '{active_window}'.", cleaned)).strip() if self._llm_fn else cleaned
        elif mode == "translate_en":
            if already_translated:
                final_text = norm.strip()
            else:
                final_text = str(self._llm_fn("Translate naturally to clean English.", norm)).strip() if self._llm_fn else norm.strip()
        else:
            selection = read_selection(clipboard=self._clipboard, sender=self._sender)
            final_text = str(self._llm_fn("Rewrite selection per instruction.", f"Selection:\n{selection}\n\nInstruction:\n{norm}")).strip() if self._llm_fn else (f"{selection} ({norm})".strip() if selection else norm.strip())
        paste_info = paste_at_cursor(final_text, active_window, delay_ms=delay_ms, clipboard=self._clipboard,
                                     sender=self._sender, restore=restore_clipboard) if (auto_paste and final_text) else None
        recorded_raw = str(source_text or raw_text or "")
        entry: dict[str, Any] = {
            "id": f"dic-{uuid.uuid4().hex[:10]}", "ts": _now_iso(), "mode": mode, "raw_text": recorded_raw,
            "final_text": final_text, "active_window": active_window, "duration_ms": int(duration_ms),
            "pasted": bool(paste_info and paste_info.get("pasted")),
        }
        with self._lock:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            with self.history_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if paste_info:
            entry["paste_info"] = paste_info
        if mode == "rewrite":
            entry["selection"] = selection
        return entry

    def dictate_from_wav(self, wav_path: Path, **kwargs: Any) -> dict[str, Any]:
        return self.process_text(self.transcribe_audio(wav_path, ladder=TRANSCRIBE_LADDER), **kwargs)

    def search_history(self, query: str = "", mode: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        if not self.history_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.history_path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and (not mode or obj.get("mode") == mode):
                rows.append(obj)
        q = str(query or "").strip()
        if not q:
            return list(reversed(rows[-max(1, int(limit)) :]))
        scored = sorted(
            ((pts, idx, r) for idx, r in enumerate(rows)
             if (pts := score_unicode_match(f"{r.get('final_text', '')} {r.get('raw_text', '')} {r.get('active_window', '')}", q)) > 0),
            key=lambda x: (x[0], x[1]), reverse=True,
        )
        return [x[2] for x in scored[: max(1, int(limit))]]
