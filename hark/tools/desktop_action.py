"""Desktop action pack internals for hark tools.

Extracted mechanically from ``hark_tools.py`` (Desktop Action Pack,
lines 384-538, plus the Desktop apps & music catalog, lines 1236-1337,
at rev 3693351) — pure code motion, with the deliberate seam change
required for the facade contract: the app/browser/media providers are
passed in by ``hark_tools`` wrappers at call time
(``resolve_app_id_fn``, ``launch_app_fn``, ``resolve_youtube_video_id_fn``,
``open_browser_url_fn``, ``validate_http_url_fn``, ``send_media_key_fn``),
so tests patching ``hark_tools._launch_app`` / ``_open_browser_url`` /
``_resolve_youtube_video_id`` / ``_send_media_key`` still reach the real
consumers. ``_APP_CATALOG`` / ``_APP_ALIASES`` / ``_WIN_MEDIA_KEYS`` /
``_SEARCH_TEMPLATES`` / ``_INNERTUBE_SEARCH`` here are the single shared
instances also re-exported by the facade.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from typing import Any, Optional


def _validate_http_url_fallback(raw: str) -> str:
    from hark.tools.browser import normalize_http_url
    clean, err = normalize_http_url(raw)
    if err or not clean:
        raise ValueError(f"Only http:// and https:// web URLs are allowed ({err or 'invalid url'}).")
    return clean


# ── Desktop Action Pack: desktop_open, media_control, read_aloud ────────────────────────────────

_SEARCH_TEMPLATES = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "spotify": "https://open.spotify.com/search/{q}",
    "google": "https://www.google.com/search?q={q}",
    "web": "https://www.google.com/search?q={q}",
}


def _validate_http_url(raw: str) -> str:
    from hark.tools.browser import normalize_http_url
    clean, err = normalize_http_url(raw)
    if err or not clean:
        raise ValueError(f"Only http:// and https:// web URLs are allowed ({err or 'invalid url'}).")
    return clean


def _open_browser_url(url: str) -> bool:
    return bool(webbrowser.open(url, new=2))


def desktop_open(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, resolve_app_id_fn=None, launch_app_fn=None, resolve_youtube_video_id_fn=None, open_browser_url_fn=None, validate_http_url_fn=None) -> dict[str, Any]:
    """Universal desktop launcher: open an app, play music, open a URL, or search the web."""
    target = str(args.get("target") or args.get("url") or args.get("query") or args.get("app") or "").strip()
    kind = str(args.get("kind") or "auto").strip().lower()
    site = str(args.get("site") or "youtube").strip().lower()
    if not target:
        return {"error": "target is required (app name, song, URL, or search query)."}
    resolve_app_id = resolve_app_id_fn if callable(resolve_app_id_fn) else _resolve_app_id
    launch_app = launch_app_fn if callable(launch_app_fn) else _launch_app
    resolve_youtube_video_id = resolve_youtube_video_id_fn if callable(resolve_youtube_video_id_fn) else _resolve_youtube_video_id
    open_browser_url = open_browser_url_fn if callable(open_browser_url_fn) else _open_browser_url
    validate_http_url = validate_http_url_fn if callable(validate_http_url_fn) else _validate_http_url_fallback

    if kind == "auto":
        if resolve_app_id(target):
            kind = "app"
        elif target.startswith(("http://", "https://")) or (
            "." in target and "://" not in target and not any(ch.isspace() for ch in target)
        ):
            kind = "url"
        else:
            kind = "search"
            if "site" not in args:
                site = "google"

    if kind == "app":
        app_id = resolve_app_id(target)
        if not app_id:
            return {
                "error": f"App '{target}' is not in the safe desktop app list. "
                         f"Available: {', '.join(sorted(_APP_CATALOG))}."
            }
        try:
            launched = launch_app(app_id)
        except Exception as exc:
            return {"error": f"Could not open {app_id}: {exc}"}
        return {"status": "opened", "kind": "app", "app": app_id, "target": launched}

    if kind == "music":
        if site == "spotify":
            url = f"https://open.spotify.com/search/{urllib.parse.quote(target)}"
            mode = "opened"
        else:
            vid = resolve_youtube_video_id(target)
            if vid:
                url = f"https://www.youtube.com/watch?v={vid}"
                mode = "playing"
            else:
                url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(target)}"
                mode = "search"
        try:
            opened = open_browser_url(url)
        except Exception as exc:
            return {"error": f"Could not open music player: {exc}"}
        return {"status": mode if opened else "requested", "kind": "music", "site": site, "query": target, "url": url}

    if kind == "url":
        try:
            url = validate_http_url(target)
        except ValueError as exc:
            return {"error": str(exc)}
        try:
            opened = open_browser_url(url)
        except Exception as exc:
            return {"error": f"Could not open browser: {exc}"}
        return {"status": "opened" if opened else "requested", "kind": "url", "url": url}

    if kind == "search":
        template = _SEARCH_TEMPLATES.get(site, _SEARCH_TEMPLATES["google"])
        url = template.format(q=urllib.parse.quote_plus(target))
        try:
            opened = open_browser_url(url)
        except Exception as exc:
            return {"error": f"Could not open browser: {exc}"}
        return {"status": "opened" if opened else "requested", "kind": "search", "site": site, "url": url}

    return {"error": "kind must be auto, app, music, url, or search."}


# Windows Virtual-Key codes for hardware media keys (no shell, no external packages).
_WIN_MEDIA_KEYS: dict[str, int] = {
    "play_pause": 0xB3,   # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,         # VK_MEDIA_NEXT_TRACK
    "previous": 0xB1,     # VK_MEDIA_PREV_TRACK
    "stop": 0xB2,         # VK_MEDIA_STOP
    "volume_up": 0xAF,    # VK_VOLUME_UP
    "volume_down": 0xAE,  # VK_VOLUME_DOWN
    "mute": 0xAD,         # VK_VOLUME_MUTE
}

_KEYEVENTF_KEYUP = 0x0002


def _send_media_key(action: str, steps: int = 1) -> None:
    if os.name == "nt":
        vk = _WIN_MEDIA_KEYS[action]
        user32 = ctypes.windll.user32
        for _ in range(steps):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        return
    if sys.platform == "darwin":
        scripts = {
            "mute": "set volume with output muted",
            "volume_up": "set volume output volume ((output volume of (get volume settings)) + 10)",
            "volume_down": "set volume output volume ((output volume of (get volume settings)) - 10)",
        }
        if action in scripts:
            subprocess.run(["osascript", "-e", scripts[action]], check=True, timeout=5,
                           stdin=subprocess.DEVNULL, capture_output=True)
            return
        raise RuntimeError(f"media_control '{action}' is not supported on macOS without a player app.")
    playerctl = shutil.which("playerctl")
    if playerctl and action in ("play_pause", "next", "previous", "stop"):
        cmd = {"play_pause": "play-pause", "next": "next", "previous": "previous", "stop": "stop"}[action]
        subprocess.run([playerctl, cmd], check=True, timeout=5,
                       stdin=subprocess.DEVNULL, capture_output=True)
        return
    raise RuntimeError(f"media_control '{action}' is not available on this OS.")


def media_control(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, send_media_key_fn=None) -> dict[str, Any]:
    """Send a media playback or volume key to the OS."""
    action = str(args.get("action") or "").strip().lower()
    send_media_key = send_media_key_fn if callable(send_media_key_fn) else _send_media_key
    if action not in _WIN_MEDIA_KEYS:
        return {"error": f"Unknown action. Choose one of: {', '.join(sorted(_WIN_MEDIA_KEYS))}.", "code": "invalid_arg"}
    try:
        steps = int(args.get("steps") or 1)
    except (TypeError, ValueError):
        return {"error": "steps must be a whole number of key presses, for example 3.", "code": "invalid_arg"}
    steps = max(1, min(steps, 10))
    if action not in ("volume_up", "volume_down"):
        steps = 1
    try:
        send_media_key(action, steps)
    except Exception as exc:
        return {"error": f"Could not control media: {exc}"}
    return {"status": "ok", "action": action, "steps": steps}


# ── Desktop apps & direct music playback ────────────────────────────────────────────────────────

# Allow-listed desktop apps: canonical id -> (Windows launch spec, macOS app name, Linux binary)
_APP_CATALOG: dict[str, tuple[str, str, str]] = {
    "spotify": ("spotify:", "Spotify", "spotify"),
    "chrome": ("chrome", "Google Chrome", "google-chrome"),
    "edge": ("msedge", "Microsoft Edge", "microsoft-edge"),
    "firefox": ("firefox", "Firefox", "firefox"),
    "vscode": ("code", "Visual Studio Code", "code"),
    "obsidian": ("obsidian://", "Obsidian", "obsidian"),
    "notepad": ("notepad", "TextEdit", "gedit"),
    "calculator": ("calc", "Calculator", "gnome-calculator"),
    "explorer": ("explorer", "Finder", "xdg-open"),
    "terminal": ("wt", "Terminal", "x-terminal-emulator"),
    "discord": ("discord:", "Discord", "discord"),
    "line": ("line:", "LINE", "line"),
    "notion": ("notion:", "Notion", "notion"),
}

_APP_ALIASES: dict[str, str] = {
    "สปอติฟาย": "spotify", "เพลง": "spotify",
    "โครม": "chrome", "กูเกิลโครม": "chrome", "google chrome": "chrome",
    "เอดจ์": "edge", "msedge": "edge",
    "ไฟร์ฟอกซ์": "firefox",
    "วีเอสโค้ด": "vscode", "vs code": "vscode", "code": "vscode",
    "ออบซิเดียน": "obsidian",
    "โน้ตแพด": "notepad", "โน๊ตแพด": "notepad",
    "เครื่องคิดเลข": "calculator", "calc": "calculator",
    "ไฟล์": "explorer", "โฟลเดอร์": "explorer", "finder": "explorer",
    "เทอร์มินัล": "terminal", "wt": "terminal",
    "ดิสคอร์ด": "discord",
    "ไลน์": "line",
    "โนชั่น": "notion",
}


def _resolve_app_id(raw: str) -> Optional[str]:
    key = re.sub(r"\s+", " ", str(raw or "").strip().lower())
    if key in _APP_CATALOG:
        return key
    return _APP_ALIASES.get(key)


def _launch_app(app_id: str) -> str:
    win_cmd, mac_app, linux_bin = _APP_CATALOG[app_id]
    if os.name == "nt":
        if ":" in win_cmd:
            os.startfile(win_cmd)  # type: ignore[attr-defined]
            return win_cmd
        exe = shutil.which(win_cmd)
        if exe:
            subprocess.Popen([exe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return exe
        os.startfile(win_cmd)  # type: ignore[attr-defined]
        return win_cmd
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-a", mac_app], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return mac_app
    exe = shutil.which(linux_bin)
    if not exe:
        raise RuntimeError(f"{linux_bin} is not installed on this machine.")
    subprocess.Popen([exe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return exe


_INNERTUBE_SEARCH = "https://www.youtube.com/youtubei/v1/search?key=AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"


def _resolve_youtube_video_id(query: str) -> Optional[str]:
    """Resolve the top YouTube search hit to a videoId via InnerTube (no API key needed).

    YouTube's results page is a JS app and no longer carries ``videoId`` in its HTML,
    so scraping it returns nothing; the same endpoint the web player itself calls does.
    """
    payload = json.dumps({
        "context": {"client": {"clientName": "WEB", "clientVersion": "2.20240101.00.00",
                               "hl": "en", "gl": "US"}},
        "query": query,
    }).encode()
    req = urllib.request.Request(
        _INNERTUBE_SEARCH, data=payload,
        headers={"Content-Type": "application/json",
                 "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return None
    stack: deque[Any] = deque([data])
    while stack:
        node = stack.popleft()
        if isinstance(node, dict):
            renderer = node.get("videoRenderer")
            if isinstance(renderer, dict):
                vid = str(renderer.get("videoId") or "")
                if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                    return vid
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None
