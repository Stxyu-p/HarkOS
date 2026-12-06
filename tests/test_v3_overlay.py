"""Unit tests for Wave 3B: hark/overlay.py (Floating Desktop Orb) & src/standalone/overlay.html."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import threading

import pytest

from hark.overlay import (
    ACTIVE_FPS,
    CHROMA_KEY,
    IDLE_FPS,
    ORB_SIZE,
    OVERLAY,
    FloatingOrbOverlay,
    compute_cursor_anchor,
    compute_edge_dock,
    fps_for_state,
    tick_ms_for_fps,
)

ROOT = Path(__file__).resolve().parent.parent
OVERLAY_PY = ROOT / "hark" / "overlay.py"
OVERLAY_HTML = ROOT / "src" / "standalone" / "overlay.html"


# ── Adaptive FPS (Strict CPU Saver) ─────────────────────────────────────────────────────────────

def test_adaptive_fps_idle_active_and_stopped() -> None:
    assert IDLE_FPS == 4
    assert ACTIVE_FPS == 30

    # Idle states -> 4 FPS (250 ms tick)
    for st in ("", "idle", "ready", "muted", "sleeping"):
        assert fps_for_state(st) == 4
    assert tick_ms_for_fps(4) == 250

    # Active / Hover / Live / Working / Tier 4 / Ripple -> 30 FPS (33 ms tick)
    for st in ("live", "listening", "speaking", "thinking", "working", "dictate", "tier4", "error"):
        assert fps_for_state(st) == 30
    assert fps_for_state("idle", hovering=True) == 30
    assert fps_for_state("idle", pending_tier4=True) == 30
    assert fps_for_state("idle", ripple_active=True) == 30
    assert tick_ms_for_fps(30) == 33

    # Stopped / Hidden -> 0 FPS (0 ms)
    for st in ("stopped", "hidden", "closed"):
        assert fps_for_state(st, hovering=True, pending_tier4=True) == 0
    assert tick_ms_for_fps(0) == 0


# ── Edge Docking Math ───────────────────────────────────────────────────────────────────────────

def test_compute_edge_dock_left_right_and_vertical_clamp() -> None:
    # Left half snaps softly to left margin
    dx, dy, side = compute_edge_dock(200, 400, 74, 1920, 1080, margin=16)
    assert (dx, dy, side) == (16, 400, "left")

    # Right half snaps softly to right margin
    dx, dy, side = compute_edge_dock(1400, 500, 74, 1920, 1080, margin=16)
    assert (dx, dy, side) == (1920 - 74 - 16, 500, "right")

    # Clamps top and bottom cleanly
    _, top_y, _ = compute_edge_dock(100, -50, 74, 1920, 1080, margin=16)
    assert top_y == 16
    _, bot_y, _ = compute_edge_dock(100, 2000, 74, 1920, 1080, margin=16)
    assert bot_y == 1080 - 74 - 16


# ── Cursor Anchor Math (Point & Ask) ────────────────────────────────────────────────────────────

def test_compute_cursor_anchor_stays_inside_viewport() -> None:
    # Center of screen -> placed cleanly to the right of cursor
    x, y = compute_cursor_anchor(800, 500, 74, 1920, 1080, offset=24, margin=12)
    assert x == 824
    assert y == 500 - 37

    # Near right edge -> flips to the left of cursor
    x, y = compute_cursor_anchor(1900, 500, 74, 1920, 1080, offset=24, margin=12)
    assert x == 1900 - 74 - 24
    assert 12 <= x <= 1920 - 74 - 12

    # Near top-left corner -> shifts cleanly within margins
    x, y = compute_cursor_anchor(5, 5, 74, 1920, 1080, offset=24, margin=12)
    assert x >= 12 and y >= 12

    # Near bottom-right corner -> clamped inside viewport
    x, y = compute_cursor_anchor(1915, 1075, 74, 1920, 1080, offset=24, margin=12)
    assert x <= 1920 - 74 - 12
    assert y <= 1080 - 74 - 12


# ── Controller Lifecycle & Headless Behavior ────────────────────────────────────────────────────

def test_overlay_singleton_lazy_stopped_and_lean() -> None:
    assert isinstance(OVERLAY, FloatingOrbOverlay)
    assert OVERLAY.is_running() is False
    assert CHROMA_KEY == "#010203"
    assert ORB_SIZE >= 48

    # Strict <350 lines discipline & zero Electron/Chromium dependencies
    src = OVERLAY_PY.read_text(encoding="utf-8")
    lines = src.splitlines()
    assert len(lines) < 350, f"hark/overlay.py must stay <350 lines (got {len(lines)})"
    assert "electron" not in src.lower() or "zero electron" in src.lower()
    assert "DragAcceptFiles" in src and "DragQueryFileW" in src and "WM_DROPFILES" in src


def test_overlay_headless_toggle_snap_and_drop() -> None:
    dropped: list[list[str]] = []
    done = threading.Event()

    def _on_drop(paths: list[str]) -> None:
        dropped.append(paths)
        done.set()

    ctrl = FloatingOrbOverlay(on_drop=_on_drop)
    assert ctrl.is_running() is False

    # Stub _run_loop so tests remain 100% headless-safe without opening a Tk window.
    started_evt = threading.Event()

    def _fake_loop() -> None:
        started_evt.set()
        ctrl._stop_event.wait(timeout=2.0)

    ctrl._run_loop = _fake_loop  # type: ignore[method-assign]
    assert ctrl.toggle(True) is True
    assert started_evt.wait(timeout=1.0)
    assert ctrl.is_running() is True

    # Point & Ask cursor snap updates anchor + triggers cyan targeting ripple
    tx, ty = ctrl.snap_near_cursor(cursor_pos=(900, 450))
    assert (tx, ty) == compute_cursor_anchor(900, 450, ctrl.orb_size, 1920, 1080)
    assert ctrl._ripple_until > 0

    # Native drag-and-drop dispatch invokes callback cleanly
    assert ctrl.handle_drop(["C:/tmp/notes.md"]) is True
    assert done.wait(timeout=1.0)
    assert dropped == [["C:/tmp/notes.md"]]

    # Clean stop terminates thread -> 0% CPU
    assert ctrl.toggle(False) is False
    assert ctrl.is_running() is False


# ── OBS Broadcast Overlay HTML & JS Syntax Gate ─────────────────────────────────────────────────

def test_obs_overlay_html_markers_and_valid_js(tmp_path: Path) -> None:
    assert OVERLAY_HTML.is_file(), "src/standalone/overlay.html missing"
    html = OVERLAY_HTML.read_text(encoding="utf-8")

    required_markers = [
        "/engine.js",
        "/api/plugins/hark/stream",
        "/api/plugins/hark/status",
        "harkCreateOrb",
        "bg-chroma",
        "#00ff00",
        "transparent",
        "obsidian-mist",
        "liquid-aurora",
        "acoustic-rings",
        "constellation",
        "subs",
        "cards",
        "overlayOrb",
        "overlaySub",
        "overlayCards",
        "visibilitychange",
        "document.hidden",
        "cancelAnimationFrame",
    ]
    for marker in required_markers:
        assert marker in html, f"overlay.html missing marker: {marker}"

    # Extract inline <script> block and verify syntax with Node.
    scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.DOTALL)
    assert len(scripts) == 1, "expected 1 inline script block in overlay.html"
    js_file = tmp_path / "overlay_inline.js"
    js_file.write_text(scripts[0], encoding="utf-8")
    proc = subprocess.run(
        ["node", "--check", str(js_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"overlay.html inline JS syntax error: {proc.stderr}"
