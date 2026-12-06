"""Smart Adaptive Vision for hark v3.

Zero-pixel active window tracker, 3 smart crop modes (window, cursor 800x600, desktop),
fast Win32 BitBlt / PIL.ImageGrab / ffmpeg capture backend, and perceptual dHash diff.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
from typing import Any, Optional

_IS_WIN = os.name == "nt"
_SRCCOPY, _DIB_RGB_COLORS, _BI_RGB = 0x00CC0020, 0, 0
Rect = tuple[int, int, int, int]  # (left, top, right, bottom)

if _IS_WIN:
    _user32, _gdi32 = ctypes.windll.user32, ctypes.windll.gdi32

    class _BIH(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
        ]

    class _BMI(ctypes.Structure):
        _fields_ = [("bmiHeader", _BIH), ("bmiColors", wintypes.DWORD * 3)]


def get_primary_screen_rect() -> Rect:
    if not _IS_WIN:
        return (0, 0, 1920, 1080)
    return (0, 0, int(_user32.GetSystemMetrics(0)) or 1920, int(_user32.GetSystemMetrics(1)) or 1080)


def get_cursor_pos() -> tuple[int, int]:
    if not _IS_WIN:
        return (0, 0)
    pt = wintypes.POINT()
    return (int(pt.x), int(pt.y)) if _user32.GetCursorPos(ctypes.byref(pt)) else (0, 0)


def get_active_window_info() -> dict[str, Any]:
    """Zero-pixel active window tracker returning {hwnd, title, rect}."""
    if not _IS_WIN:
        return {"hwnd": 0, "title": "", "rect": list(get_primary_screen_rect())}
    hwnd = int(_user32.GetForegroundWindow() or 0)
    if not hwnd:
        return {"hwnd": 0, "title": "", "rect": list(get_primary_screen_rect())}
    n = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, n + 1))
    if n > 0:
        _user32.GetWindowTextW(hwnd, buf, n + 1)
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return {"hwnd": hwnd, "title": buf.value.strip(), "rect": [int(r.left), int(r.top), int(r.right), int(r.bottom)]}


def compute_crop_rect(
    mode: str = "window",
    *,
    window_rect: Optional[Rect] = None,
    cursor_pos: Optional[tuple[int, int]] = None,
    screen_rect: Optional[Rect] = None,
    cursor_box: tuple[int, int] = (800, 600),
) -> Rect:
    """Compute clamped screen crop geometry for 'window', 'cursor', or 'desktop' mode."""
    sl, st, sr, sb = screen_rect or get_primary_screen_rect()
    sw, sh = max(1, sr - sl), max(1, sb - st)
    m = str(mode or "window").strip().lower()
    if m == "desktop":
        return (sl, st, sr, sb)
    if m == "cursor":
        cx, cy = cursor_pos if cursor_pos is not None else get_cursor_pos()
        bw, bh = min(sw, max(64, int(cursor_box[0]))), min(sh, max(64, int(cursor_box[1])))
        left = max(sl, min(cx - bw // 2, sr - bw))
        top = max(st, min(cy - bh // 2, sb - bh))
        return (left, top, left + bw, top + bh)
    if window_rect is None:
        r = get_active_window_info()["rect"]
        window_rect = (int(r[0]), int(r[1]), int(r[2]), int(r[3]))
    wl, wt, wr, wb = window_rect
    cl, ct = max(sl, min(wl, sr)), max(st, min(wt, sb))
    cr, cb = max(cl, min(wr, sr)), max(ct, min(wb, sb))
    return (sl, st, sr, sb) if (cr - cl < 32 or cb - ct < 32) else (cl, ct, cr, cb)


def encode_rgb_bmp(width: int, height: int, bgr_bottom_up: bytes) -> bytes:
    """Wrap raw 24-bit BGR bottom-up DIB scanlines (4-byte aligned) in a valid BMP."""
    fh = struct.pack("<2sIHHI", b"BM", 54 + len(bgr_bottom_up), 0, 0, 54)
    dh = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, _BI_RGB, len(bgr_bottom_up), 2835, 2835, 0, 0)
    return fh + dh + bgr_bottom_up


def capture_rect_bmp(rect: Rect) -> bytes:
    """Fast zero-dependency Win32 BitBlt screen capture returning BMP bytes."""
    if not _IS_WIN:
        raise RuntimeError("Win32 BitBlt capture is only available on Windows.")
    left, top, right, bottom = rect
    w, h = max(1, int(right - left)), max(1, int(bottom - top))
    hdc_scr = _user32.GetDC(0)
    if not hdc_scr:
        raise RuntimeError("GetDC(0) failed.")
    hdc_mem = _gdi32.CreateCompatibleDC(hdc_scr)
    hbmp = _gdi32.CreateCompatibleBitmap(hdc_scr, w, h)
    old = _gdi32.SelectObject(hdc_mem, hbmp)
    try:
        if not _gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_scr, int(left), int(top), _SRCCOPY):
            raise RuntimeError("Win32 BitBlt failed.")
        stride = ((w * 3 + 3) // 4) * 4
        buf = ctypes.create_string_buffer(stride * h)
        bmi = _BMI()
        bmi.bmiHeader.biSize, bmi.bmiHeader.biWidth, bmi.bmiHeader.biHeight = ctypes.sizeof(_BIH), w, h
        bmi.bmiHeader.biPlanes, bmi.bmiHeader.biBitCount, bmi.bmiHeader.biCompression = 1, 24, _BI_RGB
        if _gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), _DIB_RGB_COLORS) == 0:
            raise RuntimeError("GetDIBits returned 0 scanlines.")
        return encode_rgb_bmp(w, h, buf.raw)
    finally:
        _gdi32.SelectObject(hdc_mem, old)
        _gdi32.DeleteObject(hbmp)
        _gdi32.DeleteDC(hdc_mem)
        _user32.ReleaseDC(0, hdc_scr)


def capture_rect_jpeg(rect: Rect, *, quality: int = 75, max_width: int = 1280) -> tuple[bytes, str]:
    """Capture screen rect -> (image_bytes, mime): PIL.ImageGrab -> Win32 BitBlt -> ffmpeg."""
    left, top, right, bottom = rect
    w, h = max(1, int(right - left)), max(1, int(bottom - top))
    try:
        from PIL import ImageGrab  # type: ignore[import-not-found]
        img = ImageGrab.grab(bbox=(left, top, right, bottom))
        if img.width > max_width:
            img = img.resize((int(max_width), max(1, int(img.height * (max_width / float(img.width))))))
        out = io.BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=quality)
        return out.getvalue(), "image/jpeg"
    except Exception:
        pass
    if _IS_WIN:
        try:
            return capture_rect_bmp(rect), "image/bmp"
        except Exception:
            pass
    ff = shutil.which("ffmpeg")
    if ff and _IS_WIN:
        tmp = Path(tempfile.mkdtemp(prefix="hark-vis-"))
        out_p = tmp / "cap.jpg"
        try:
            subprocess.run(
                [ff, "-hide_banner", "-loglevel", "error", "-f", "gdigrab", "-offset_x", str(left),
                 "-offset_y", str(top), "-video_size", f"{w}x{h}", "-i", "desktop", "-frames:v", "1",
                 "-vf", f"scale='min({int(max_width)},iw)':-2", "-q:v", "5", "-y", str(out_p)],
                check=True, timeout=10, stdin=subprocess.DEVNULL, capture_output=True,
            )
            if out_p.exists():
                return out_p.read_bytes(), "image/jpeg"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    raise RuntimeError("No screenshot backend available (requires Windows BitBlt, Pillow, or ffmpeg).")


def _decode_bmp_gray_9x8(img_bytes: bytes) -> Optional[list[list[int]]]:
    if len(img_bytes) < 54 or img_bytes[:2] != b"BM":
        return None
    px_off = struct.unpack_from("<I", img_bytes, 10)[0]
    w, raw_h = struct.unpack_from("<ii", img_bytes, 18)
    bpp = struct.unpack_from("<H", img_bytes, 28)[0]
    if w <= 0 or raw_h == 0 or bpp not in (24, 32):
        return None
    top_down, h, bpx = raw_h < 0, abs(raw_h), bpp // 8
    stride = ((w * bpx + 3) // 4) * 4
    if px_off + stride * h > len(img_bytes):
        return None
    grid: list[list[int]] = []
    for gy in range(8):
        sy = min(h - 1, int((gy + 0.5) * h / 8.0))
        base = px_off + (sy if top_down else (h - 1 - sy)) * stride
        row: list[int] = []
        for gx in range(9):
            p = base + min(w - 1, int((gx + 0.5) * w / 9.0)) * bpx
            row.append((img_bytes[p + 2] * 77 + img_bytes[p + 1] * 150 + img_bytes[p] * 29) >> 8)
        grid.append(row)
    return grid


def _decode_gray_9x8(img_bytes: bytes) -> list[list[int]]:
    if (bmp := _decode_bmp_gray_9x8(img_bytes)) is not None:
        return bmp
    try:
        from PIL import Image  # type: ignore[import-not-found]
        with Image.open(io.BytesIO(img_bytes)) as im:
            px = list(im.convert("L").resize((9, 8)).getdata())
            return [px[r * 9:(r + 1) * 9] for r in range(8)]
    except Exception:
        n = max(1, len(img_bytes))
        return [[img_bytes[((r * 9 + c) * n) // 72] for c in range(9)] for r in range(8)]


def compute_dhash(img_bytes: bytes) -> int:
    """Compute a 64-bit perceptual difference hash (dHash) over a 9x8 grayscale grid."""
    if not img_bytes:
        return 0
    bits = 0
    for row in _decode_gray_9x8(img_bytes):
        for col in range(8):
            bits = (bits << 1) | (1 if row[col] > row[col + 1] else 0)
    return bits


def hamming_distance(hash_a: int, hash_b: int) -> int:
    return (int(hash_a) ^ int(hash_b)).bit_count()


class FrameDiffTracker:
    """Stateful perceptual dHash duplicate-frame suppressor."""

    def __init__(self) -> None:
        self.last_hash: Optional[int] = None

    def reset(self) -> None:
        self.last_hash = None

    def image_changed(self, img_bytes: bytes, threshold: int = 6) -> bool:
        h = compute_dhash(img_bytes)
        if self.last_hash is None or hamming_distance(self.last_hash, h) >= int(threshold):
            self.last_hash = h
            return True
        return False


_DEFAULT_TRACKER = FrameDiffTracker()


def image_changed(img_bytes: bytes, threshold: int = 6, *, tracker: Optional[FrameDiffTracker] = None) -> bool:
    """Return True if frame perceptually differs from previous frame by >= threshold bits."""
    return (tracker or _DEFAULT_TRACKER).image_changed(img_bytes, threshold=threshold)


def capture_smart(
    mode: str = "window",
    *,
    max_width: int = 1280,
    cursor_box: tuple[int, int] = (800, 600),
    dedup_tracker: Optional[FrameDiffTracker] = None,
    diff_threshold: int = 6,
) -> dict[str, Any]:
    """Capture active window, cursor neighborhood, or desktop with optional dHash dedup."""
    active = get_active_window_info()
    rect = compute_crop_rect(mode, window_rect=tuple(active["rect"]), cursor_box=cursor_box)  # type: ignore[arg-type]
    data, mime = capture_rect_jpeg(rect, max_width=max_width)
    if dedup_tracker is not None and not dedup_tracker.image_changed(data, threshold=diff_threshold):
        return {"skipped": True, "reason": "unchanged_frame", "mode": mode, "rect": list(rect), "window": active["title"]}
    return {"skipped": False, "mode": mode, "rect": list(rect), "window": active["title"],
            "mime": mime, "bytes": len(data), "image": base64.b64encode(data).decode("ascii")}
