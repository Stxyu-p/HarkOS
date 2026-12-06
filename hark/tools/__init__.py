"""hark v3 Tools package: declarative registry, files, native Windows shell, desktop, and vision."""

from .registry import ToolPipeline, ToolRegistry, ToolSpec
from .files import (
    classify_write_tier,
    fs_find,
    fs_grep,
    fs_list,
    fs_read,
    fs_undo,
    fs_write,
    is_secret_path,
    resolve_scoped_path,
)
from .shell import classify_shell_tier, win_run
from .desktop import (
    MouseGuard,
    _UiaWorker,
    desktop_click_point,
    desktop_drag,
    desktop_hotkey,
    desktop_scroll,
    desktop_type,
    focus_window,
    list_windows,
    parse_hotkey,
    verify_uia_diff,
)
from .vision import (
    FrameDiffTracker,
    capture_rect_bmp,
    capture_rect_jpeg,
    capture_smart,
    compute_crop_rect,
    compute_dhash,
    encode_rgb_bmp,
    get_active_window_info,
    hamming_distance,
    image_changed,
)

__all__ = [
    "ToolSpec", "ToolRegistry", "ToolPipeline",
    "is_secret_path", "resolve_scoped_path", "classify_write_tier",
    "fs_list", "fs_find", "fs_read", "fs_grep", "fs_write", "fs_undo",
    "classify_shell_tier", "win_run",
    "MouseGuard", "_UiaWorker", "verify_uia_diff", "parse_hotkey",
    "list_windows", "focus_window", "desktop_scroll", "desktop_click_point",
    "desktop_drag", "desktop_type", "desktop_hotkey",
    "FrameDiffTracker", "get_active_window_info", "compute_crop_rect",
    "encode_rgb_bmp", "capture_rect_bmp", "capture_rect_jpeg", "capture_smart",
    "compute_dhash", "hamming_distance", "image_changed",
]
