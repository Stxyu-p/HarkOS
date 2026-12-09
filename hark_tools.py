"""Declarative server tool registry and Desktop Action Pack for hark.

One place to define a server-side voice tool:
    ToolSpec(name, description, properties, required, handler, label, setting=...)

Both ``tool_catalog()`` and ``run_server_tool()`` read from this registry, so adding a
new server tool does not require editing five files or risking a forgotten setting gate.
"""

from __future__ import annotations

import ctypes
import html as _html
import http.client
import ipaddress
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from collections import deque
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

from hark_paths import resolve_user_paths


_S = {"type": "STRING"}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    handler: Callable[[dict[str, Any], Optional[dict[str, Any]]], dict[str, Any]]
    label: str
    properties: dict[str, Any] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    setting: Optional[str] = None
    default_enabled: bool = True
    posix_only: bool = False
    delegate_gate: bool = False
    async_reply: bool = False
    where: str = "server"
    tier: Any = 0
    verify: Any = None
    routing_hint: str = ""
    group: str = "general"
    catalog_visible: bool = True

    def resolve_tier(self, args: dict[str, Any], ctx: dict[str, Any]) -> int:
        raw = self.tier(args, ctx) if callable(self.tier) else self.tier
        return max(0, min(4, int(raw)))

    def declaration(self) -> dict[str, Any]:
        decl: dict[str, Any] = {"name": self.name, "description": self.description}
        if self.properties:
            decl["parameters"] = {"type": "OBJECT", "properties": self.properties}
            if self.required:
                decl["parameters"]["required"] = list(self.required)
        return decl

    def is_enabled(self, settings: dict[str, Any]) -> bool:
        if self.posix_only and os.name != "posix":
            return False
        if self.setting is None:
            return True
        return bool(settings.get(self.setting, self.default_enabled))


_CORE_REF: Any = None
_CORE_TOOLS_REGISTERED = False


def bind_core(core_module: Any) -> None:
    global _CORE_REF, _TIMERS_RESTORED
    _CORE_REF = core_module
    if not _TIMERS_RESTORED:
        _TIMERS_RESTORED = True
        try:
            _restore_timers()
        except Exception:
            pass


def _core() -> Any:
    if _CORE_REF is not None:
        return _CORE_REF
    return sys.modules.get("hermes_hark_core") or sys.modules.get("hark_core")


def _local_tts_voice() -> str:
    """The chosen local TTS voice, or "" for language auto-pick."""
    core = _core()
    if core is None:
        return ""
    voice = str(core.load_settings().get("tts_voice") or "auto").strip()
    return "" if voice in ("", "auto") else voice


def register_core_tools(core: Any) -> None:
    """Register the built-in server tools (memory, system, shell, project files) once."""
    global _CORE_TOOLS_REGISTERED
    bind_core(core)
    if _CORE_TOOLS_REGISTERED:
        return
    _CORE_TOOLS_REGISTERED = True

    REGISTRY.register(ToolSpec(
        name="recall_memory",
        label="Searched memory",
        group="memory",
        routing_hint="Search long-term memory for preferences, decisions, or past facts.",
        description="Search long-term memory (memcore or local) for user preferences, decisions, or context.",
        properties={"query": {**_S, "description": "Search keywords."}},
        required=("query",),
        handler=lambda a, _ctx: _core().recall_memory(a.get("query", "")),
    ))
    REGISTRY.register(ToolSpec(
        name="remember",
        label="Saved memory",
        group="memory",
        routing_hint="Save one durable preference, decision, rule, or standing fact.",
        description="Save one durable fact, preference, decision, or rule to long-term memory.",
        properties={
            "text": {**_S, "description": "Self-contained fact."},
            "type": {**_S, "enum": ["fact", "decision", "preference", "note", "lesson"]},
        },
        required=("text",),
        handler=lambda a, _ctx: _core().remember(a.get("text", ""), str(a.get("type") or "")),
    ))
    REGISTRY.register(ToolSpec(
        name="search_conversations",
        label="Searched past chats",
        catalog_visible=False,
        description="Full-text search over past conversations.",
        properties={
            "query": {**_S, "description": "Keywords or a phrase."},
            "sort": {**_S, "enum": ["relevance", "newest", "oldest"]},
        },
        required=("query",),
        handler=lambda a, _ctx: _core().search_conversations(a.get("query", ""), str(a.get("sort") or "")),
    ))
    REGISTRY.register(ToolSpec(
        name="system_check",
        label="System check",
        setting="system_checks",
        default_enabled=False,
        catalog_visible=False,
        description="Read-only system checks.",
        properties={
            "check": {**_S, "enum": sorted(core.SYSTEM_CHECKS)},
        },
        required=("check",),
        handler=lambda a, _ctx: _core().system_check(a.get("check", "")),
    ))
    REGISTRY.register(ToolSpec(
        name="run_readonly",
        label="Ran a read-only command",
        setting="readonly_shell",
        default_enabled=False,
        posix_only=True,
        delegate_gate=True,
        description="Run one read-only POSIX command.",
        properties={
            "command": {**_S},
            "why": {**_S},
        },
        required=("command", "why"),
        handler=lambda a, ctx: _core().run_readonly(a, ctx),
    ))
    REGISTRY.register(ToolSpec(
        name="read_file",
        label="Read a project file",
        setting="file_tools",
        default_enabled=True,
        catalog_visible=False,
        description="Legacy alias for files(action='read').",
        properties={
            "path": {**_S},
            "offset": {"type": "INTEGER"},
            "limit": {"type": "INTEGER"},
        },
        required=("path",),
        # Same scope rules as files(action='read'); the old project_file reader rejected
        # absolute paths and dotfiles, so the "alias" failed where files succeeded.
        handler=lambda a, ctx: v3_files({"action": "read", "path": a.get("path"),
                                        "offset": a.get("offset"), "limit": a.get("limit")}, ctx),
    ))
    REGISTRY.register(ToolSpec(
        name="grep_project",
        label="Searched the project",
        setting="file_tools",
        default_enabled=True,
        catalog_visible=False,
        description="Legacy alias for files(action='grep').",
        properties={
            "pattern": {**_S},
            "glob": {**_S},
            "ignore_case": {"type": "BOOLEAN"},
            "limit": {"type": "INTEGER"},
        },
        required=("pattern",),
        handler=lambda a, _ctx: _core().grep_project(a),
    ))
    REGISTRY.register(ToolSpec(
        name="edit_line",
        label="Proposed a file edit",
        setting="file_edits",
        default_enabled=True,
        catalog_visible=False,
        description="Legacy alias for files(action='write').",
        properties={
            "path": {**_S},
            "op": {**_S, "enum": ["replace", "append"]},
            "old": {**_S},
            "new": {**_S},
        },
        required=("path", "new"),
        handler=lambda a, _ctx: _core().edit_project_file(a),
    ))
    REGISTRY.register(ToolSpec(
        name="undo_edit",
        label="Undid a file edit",
        setting="file_edits",
        default_enabled=True,
        catalog_visible=False,
        description="Legacy alias for files(action='undo').",
        properties={"path": {**_S}},
        required=("path",),
        handler=lambda a, _ctx: _core().undo_project_file(a),
    ))


class _CoreAttr:
    """Resolves a core singleton on each access, so the pipeline can exist before bind_core()."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, item: str) -> Any:
        core = _core()
        target = getattr(core, self._name, None) if core is not None else None
        if target is None:
            return lambda *a, **k: None
        try:
            return getattr(target, item)
        except AttributeError:
            return None


def _core_attr(name: str) -> Any:
    return _CoreAttr(name)


def _capture_evolution_incident(
    tool: str, error: str, args: dict[str, Any], ctx: dict[str, Any],
) -> None:
    core = _core()
    callback = getattr(core, "capture_evolution_incident", None) if core is not None else None
    if callable(callback):
        safe_args = {"__argument_keys": sorted(str(key)[:80] for key in (args or {}).keys())[:40]}
        callback(tool, error, safe_args, ctx)


class _SpecView:
    """A hark_tools ToolSpec seen through what hark.tools.registry.ToolPipeline expects."""

    def __init__(self, spec: "ToolSpec") -> None:
        self._spec = spec
        self.name = spec.name
        self.label = spec.label
        self.progress_label = spec.label
        self.setting = spec.setting
        self.default_enabled = spec.default_enabled
        self.handler = spec.handler
        self.verify = spec.verify
        self.trimtok_kind = None

    def is_enabled(self, settings: dict[str, Any]) -> bool:
        return True if self._spec.delegate_gate else self._spec.is_enabled(settings)

    def resolve_tier(self, args: dict[str, Any], ctx: dict[str, Any]) -> int:
        return self._spec.resolve_tier(args, ctx)


class _RegistryView:
    def __init__(self, registry: "ToolRegistry") -> None:
        self._registry = registry

    def get(self, name: str) -> Optional["_SpecView"]:
        spec = self._registry.get(name)
        return _SpecView(spec) if spec is not None else None


class ToolRegistry:
    """Thread-safe registry for server tools."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pipeline_lock = threading.Lock()
        self._pipeline: Any = None
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        with self._lock:
            self._tools[spec.name] = spec
        return spec

    def get(self, name: str) -> Optional[ToolSpec]:
        with self._lock:
            return self._tools.get(name)

    def names(self) -> set[str]:
        with self._lock:
            return set(self._tools.keys())

    def catalog(self, settings: dict[str, Any], *, include_hidden: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            specs = list(self._tools.values())
        out: list[dict[str, Any]] = []
        for spec in specs:
            if (include_hidden or spec.catalog_visible) and spec.is_enabled(settings):
                entry: dict[str, Any] = {
                    "declaration": spec.declaration(),
                    "where": spec.where,
                    "label": spec.label,
                    "routing_hint": spec.routing_hint,
                    "group": spec.group,
                }
                if spec.async_reply:
                    entry["async"] = True
                out.append(entry)
        return out

    def disabled_tools(self, settings: dict[str, Any]) -> list[tuple[str, str]]:
        with self._lock:
            specs = list(self._tools.values())
        return [
            (spec.name, spec.setting)
            for spec in specs
            if spec.catalog_visible
            and not (spec.posix_only and os.name != "posix")
            and spec.setting
            and not spec.is_enabled(settings)
        ]

    def dispatch(
        self,
        name: str,
        args: dict[str, Any],
        settings: dict[str, Any],
        context: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        spec = self.get(name)
        if spec is None:
            return None
        if not spec.delegate_gate and not spec.is_enabled(settings):
            return {"error": f"{name} is turned off in the hark settings."}
        ctx = dict(context or {})
        ctx.setdefault("settings", settings)
        return self.pipeline().execute(name, args, ctx)

    def pipeline(self) -> Any:
        """One ToolPipeline over this registry: enabled check, secret guard, tier, progress."""
        with self._pipeline_lock:
            if self._pipeline is None:
                from hark.tools.registry import ToolPipeline

                self._pipeline = ToolPipeline(
                    _RegistryView(self),
                    settings_provider=lambda: {},
                    approval_queue=_core_attr("APPROVAL_QUEUE"),
                    scope_store=_core_attr("APPROVAL_SCOPES"),
                    progress_bus=_core_attr("PROGRESS_BUS"),
                    incident_callback=_capture_evolution_incident,
                )
            return self._pipeline


REGISTRY = ToolRegistry()


# ── Desktop Action Pack: desktop_open, media_control, read_aloud ────────────────────────────────

_SEARCH_TEMPLATES = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "spotify": "https://open.spotify.com/search/{q}",
    "google": "https://www.google.com/search?q={q}",
    "web": "https://www.google.com/search?q={q}",
}


def _validate_http_url(raw: str) -> str:
    from hark.tools.bsk_driver import normalize_http_url
    clean, err = normalize_http_url(raw)
    if err or not clean:
        raise ValueError(f"Only http:// and https:// web URLs are allowed ({err or 'invalid url'}).")
    return clean


def _open_browser_url(url: str) -> bool:
    return bool(webbrowser.open(url, new=2))


def desktop_open(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Universal desktop launcher: open an app, play music, open a URL, or search the web."""
    target = str(args.get("target") or args.get("url") or args.get("query") or args.get("app") or "").strip()
    kind = str(args.get("kind") or "auto").strip().lower()
    site = str(args.get("site") or "youtube").strip().lower()
    if not target:
        return {"error": "target is required (app name, song, URL, or search query)."}

    if kind == "auto":
        if _resolve_app_id(target):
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
        app_id = _resolve_app_id(target)
        if not app_id:
            return {
                "error": f"App '{target}' is not in the safe desktop app list. "
                         f"Available: {', '.join(sorted(_APP_CATALOG))}."
            }
        try:
            launched = _launch_app(app_id)
        except Exception as exc:
            return {"error": f"Could not open {app_id}: {exc}"}
        return {"status": "opened", "kind": "app", "app": app_id, "target": launched}

    if kind == "music":
        if site == "spotify":
            url = f"https://open.spotify.com/search/{urllib.parse.quote(target)}"
            mode = "opened"
        else:
            vid = _resolve_youtube_video_id(target)
            if vid:
                url = f"https://www.youtube.com/watch?v={vid}"
                mode = "playing"
            else:
                url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(target)}"
                mode = "search"
        try:
            opened = _open_browser_url(url)
        except Exception as exc:
            return {"error": f"Could not open music player: {exc}"}
        return {"status": mode if opened else "requested", "kind": "music", "site": site, "query": target, "url": url}

    if kind == "url":
        try:
            url = _validate_http_url(target)
        except ValueError as exc:
            return {"error": str(exc)}
        try:
            opened = _open_browser_url(url)
        except Exception as exc:
            return {"error": f"Could not open browser: {exc}"}
        return {"status": "opened" if opened else "requested", "kind": "url", "url": url}

    if kind == "search":
        template = _SEARCH_TEMPLATES.get(site, _SEARCH_TEMPLATES["google"])
        url = template.format(q=urllib.parse.quote_plus(target))
        try:
            opened = _open_browser_url(url)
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


def media_control(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Send a media playback or volume key to the OS."""
    action = str(args.get("action") or "").strip().lower()
    if action not in _WIN_MEDIA_KEYS:
        return {"error": f"Unknown action. Choose one of: {', '.join(sorted(_WIN_MEDIA_KEYS))}."}
    try:
        steps = int(args.get("steps") or 1)
    except (TypeError, ValueError):
        steps = 1
    steps = max(1, min(steps, 10))
    if action not in ("volume_up", "volume_down"):
        steps = 1
    try:
        _send_media_key(action, steps)
    except Exception as exc:
        return {"error": f"Could not control media: {exc}"}
    return {"status": "ok", "action": action, "steps": steps}


# ── Story / Document Aloud Reader (chunked + bookmarked per profile) ────────────────────────────

_READER_LOCK = threading.Lock()
_READER_STATE: dict[str, dict[str, Any]] = {}
_READER_MAX_BYTES = 1_500_000  # 1.5 MB text/HTML cap per story/chapter
_READER_DEFAULT_CHARS = 1200


class _TextExtractor(HTMLParser):
    """Strip scripts, styles, and HTML tags into clean speech-ready paragraphs."""

    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self._parts: list[str] = []
        self._in_title = False
        self.title = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg", "nav", "footer"):
            self._skip += 1
        elif t == "title":
            self._in_title = True
        elif t in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "blockquote"):
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg", "nav", "footer") and self._skip > 0:
            self._skip -= 1
        elif t == "title":
            self._in_title = False
        elif t in ("p", "div", "li", "h1", "h2", "h3", "h4", "blockquote"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title and not self.title:
            self.title = re.sub(r"\s+", " ", data).strip()[:120]
        if self._skip == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = _html.unescape("".join(self._parts))
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)


def _strip_html(raw: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    return parser.title, parser.text()


def _split_chunks(text: str, chunk_chars: int) -> list[str]:
    """Split text into natural paragraph/sentence chunks of roughly chunk_chars."""
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        end = min(n, pos + chunk_chars)
        if end < n:
            # Prefer paragraph break, then sentence/space break.
            window = text[pos:end]
            cut = window.rfind("\n")
            if cut < chunk_chars // 3:
                for sep in (". ", "! ", "? ", "ฯ ", " "):
                    idx = window.rfind(sep)
                    if idx >= chunk_chars // 2:
                        cut = idx + len(sep)
                        break
            if cut > 0:
                end = pos + cut
        piece = text[pos:end].strip()
        if piece:
            chunks.append(piece)
        pos = end if end > pos else pos + chunk_chars
    return chunks


def _resolve_public_fetch_target(raw: str) -> tuple[str, str, int, str]:
    """Validate and resolve a public target once; the returned IP is used for the socket."""
    url = _validate_http_url(raw)
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("Web fetch requires a public http(s) URL without embedded credentials.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("Web fetch URL has an invalid port.") from exc
    if port not in (80, 443):
        raise ValueError("Web fetch only allows standard HTTP/HTTPS ports (80 and 443).")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home")):
        raise ValueError("Web fetch cannot access local or private network hosts.")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            resolved = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError(f"Web fetch could not resolve the public host: {host}") from exc
        addresses = list(dict.fromkeys(
            ipaddress.ip_address(item[4][0].split("%", 1)[0]) for item in resolved
        ))
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("Web fetch cannot access local or private network addresses.")
    # Pin the validated address. The HTTP Host header and TLS SNI still use the hostname.
    return url, host, port, addresses[0].compressed


def _validate_public_fetch_url(raw: str) -> str:
    return _resolve_public_fetch_target(raw)[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, *args, pinned_ip: str, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, *args, **kwargs)

    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self._tunnel()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *args, pinned_ip: str, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, *args, **kwargs)

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            sock = self.sock
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    handler_order = 490

    def __init__(self, pins):
        super().__init__()
        self._pins = pins

    def http_open(self, req):
        def connection(host, **kwargs):
            parsed = urllib.parse.urlsplit("//" + host)
            key = ((parsed.hostname or "").lower(), parsed.port or 80)
            return _PinnedHTTPConnection(host, pinned_ip=self._pins[key], **kwargs)
        return self.do_open(connection, req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    handler_order = 490

    def __init__(self, pins):
        super().__init__(context=ssl.create_default_context())
        self._pins = pins

    def https_open(self, req):
        def connection(host, **kwargs):
            parsed = urllib.parse.urlsplit("//" + host)
            key = ((parsed.hostname or "").lower(), parsed.port or 443)
            return _PinnedHTTPSConnection(host, pinned_ip=self._pins[key], **kwargs)
        return self.do_open(connection, req, context=self._context, check_hostname=self._check_hostname)


class _PublicFetchRedirectHandler(urllib.request.HTTPRedirectHandler):
    handler_order = 490

    def __init__(self, pins):
        super().__init__()
        self._pins = pins

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        _, host, port, pinned_ip = _resolve_public_fetch_target(target)
        self._pins[(host, port)] = pinned_ip
        return super().redirect_request(req, fp, code, msg, headers, target)


def _fetch_url_text(url: str) -> tuple[str, str]:
    safe_url, host, port, pinned_ip = _resolve_public_fetch_target(url)
    pins = {(host, port): pinned_ip}
    req = urllib.request.Request(safe_url, headers={"User-Agent": "hark-reader/1.0"})
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PublicFetchRedirectHandler(pins),
        _PinnedHTTPHandler(pins),
        _PinnedHTTPSHandler(pins),
    )
    with opener.open(req, timeout=15) as resp:
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl()
        data = resp.read(_READER_MAX_BYTES + 1)
    if len(data) > _READER_MAX_BYTES:
        data = data[:_READER_MAX_BYTES]
    text = data.decode("utf-8", errors="replace")
    if "html" in ctype or "<html" in text[:400].lower() or "<body" in text[:1000].lower():
        return _strip_html(text)
    return urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1] or final_url, text


def _load_story_source(source: str, project_root: Optional[Path]) -> tuple[str, str]:
    source = source.strip()
    if source.startswith(("http://", "https://")):
        url = _validate_http_url(source)
        return _fetch_url_text(url)

    # Local text/markdown/html file inside project_root (never hidden or outside root).
    if project_root is None:
        raise ValueError("No project folder is set for local files. Pass an http(s) URL or set project_root.")
    raw = source.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError("Give the file path relative to the project folder, or an http(s) URL.")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError("That path is outside the project folder.")
    if any(p.startswith(".") for p in parts):
        raise ValueError("Hidden files and folders are off limits.")
    target = (project_root / "/".join(parts)).resolve()
    if target != project_root and project_root not in target.parents:
        raise ValueError("That path is outside the project folder.")
    if not target.is_file():
        near = _core()._files()._near_miss(source)
        if near:
            raise ValueError(f"No file at {source}. Closest matches: {near}. Pass one of those as source.")
        if "/" not in raw and "." not in Path(raw).name:
            raise ValueError(f"No file at {source}, and that looks like a title rather than a path. "
                             "Find the file with grep_project first, then pass its path, or pass an http(s) URL.")
        raise ValueError(f"No file at {source}.")
    data = target.read_bytes()[:_READER_MAX_BYTES]
    if b"\x00" in data[:4096]:
        raise ValueError("That is a binary file, not readable text.")
    text = data.decode("utf-8", errors="replace")
    if target.suffix.lower() in (".html", ".htm"):
        title, clean = _strip_html(text)
        return title or target.name, clean
    return target.name, text


def _bookmark_file() -> Optional[Path]:
    core = _core()
    if core is None:
        return None
    try:
        return Path(core._home()) / "hark" / "reading.json"
    except Exception:
        return None


def _load_bookmarks() -> dict[str, Any]:
    path = _bookmark_file()
    if path is None or not path.is_file():
        return {"last": "", "books": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"last": str(data.get("last") or ""), "books": dict(data.get("books") or {})}
    except (OSError, ValueError):
        pass
    return {"last": "", "books": {}}


def _bookmark_match(name: str) -> str:
    """Canonical source for a bookmark whose title or source the user just said."""
    want = str(name or "").strip().lower()
    if not want:
        return ""
    for src, info in (_load_bookmarks().get("books") or {}).items():
        title = str((info or {}).get("title") or "").strip().lower()
        if want in (str(src).strip().lower(), title):
            return str(src)
    return ""


def _save_bookmark(source: str, title: str, index: int, total: int, chars: int) -> None:
    path = _bookmark_file()
    if path is None:
        return
    try:
        data = _load_bookmarks()
        data["last"] = source
        data["books"][source] = {
            "title": title, "index": index, "total": total, "chars": chars, "updated": int(time.time())
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _list_readable_files(project_root: Optional[Path]) -> list[str]:
    if project_root is None or not project_root.is_dir():
        return []
    exts = {".txt", ".md", ".html", ".htm"}
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(project_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in skip)
        base = Path(dirpath)
        for fn in sorted(filenames):
            if fn.startswith(".") or Path(fn).suffix.lower() not in exts:
                continue
            try:
                rel = str((base / fn).relative_to(project_root)).replace("\\", "/")
            except ValueError:
                continue
            found.append(rel)
            if len(found) >= 30:
                return found
    return found


def _summarise_for_reading(text: str, title: str) -> Optional[str]:
    """Condense long articles/docs for spoken reading via workhorse pool (best-effort)."""
    core = _core()
    if core is None:
        return None
    try:
        pool_mod = core._pool()
        fallback_key, _ = core.resolve_api_key()
        out = pool_mod.generate_text(
            f"Summarise '{title}' for spoken audio in clear, natural paragraphs (same language as the text, no markdown):\n\n{text[:12000]}",
            models=pool_mod.FAST_TEXT_LADDER,
            max_tokens=500,
            timeout=12,
            fallback_key=fallback_key or "",
        )
        return str(out.get("text") or "").strip() or None
    except Exception:
        return None


def read_aloud(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Universal reader: read any file, web URL, or clipboard aloud in passages with persistent bookmarks."""
    ctx = context or {}
    scope = str(ctx.get("scope") or "default")
    project_root: Optional[Path] = ctx.get("project_root")

    source = str(args.get("source") or "").strip()
    action = str(args.get("action") or ("start" if source else "next")).strip().lower()
    mode = str(args.get("mode") or "verbatim").strip().lower()
    speak = str(args.get("speak") or "voice").strip().lower()
    if action == "stop":
        core = _core()
        return core._tts().SPEAKER.stop() if core is not None else {"status": "idle"}
    if action == "list":
        bm = _load_bookmarks()
        return {
            "status": "library",
            "last": bm.get("last") or "",
            "bookmarks": [
                {"source": src, "title": info.get("title", src), "chunk": int(info.get("index", 0)) + 1, "total": info.get("total", 0)}
                for src, info in (bm.get("books") or {}).items()
            ][:15],
            "files": _list_readable_files(project_root),
        }

    max_chunk = 6000 if speak == "local" else 3000
    default_chunk = 3500 if speak == "local" else _READER_DEFAULT_CHARS
    try:
        chunk_chars = int(args.get("chars") or default_chunk)
    except (TypeError, ValueError):
        chunk_chars = default_chunk
    chunk_chars = max(300, min(chunk_chars, max_chunk))

    if source and action in ("start", "next", "resume"):
        if source.lower() == "clipboard":
            clip = read_clipboard({})
            if clip.get("refused") or clip.get("error"):
                return clip
            full_text = str(clip.get("text") or "").strip()
            title = "Clipboard"
        else:
            try:
                title, full_text = _load_story_source(source, project_root)
            except (ValueError, OSError, urllib.error.URLError) as exc:
                saved = _bookmark_match(source)
                if not saved or saved == source:
                    return {"error": str(exc),
                            "note": "No saved reading matches that name either. Call read_aloud with "
                                    "action='list' to see what is open."}
                source, action = saved, "resume"
                try:
                    title, full_text = _load_story_source(source, project_root)
                except (ValueError, OSError, urllib.error.URLError) as again:
                    return {"error": str(again)}
        if mode == "summary" and len(full_text) > 600:
            summarised = _summarise_for_reading(full_text, title)
            if summarised:
                full_text = summarised
        chunks = _split_chunks(full_text, chunk_chars)
        if not chunks:
            return {"error": "That source has no readable text."}
        start_idx = 0
        if action == "resume" and source.lower() != "clipboard":
            saved = (_load_bookmarks().get("books") or {}).get(source)
            if isinstance(saved, dict):
                start_idx = max(0, min(int(saved.get("index", 0)), len(chunks) - 1))
        book = {"source": source, "title": title, "chunks": chunks, "index": start_idx, "chars": chunk_chars}
        with _READER_LOCK:
            _READER_STATE[scope] = book
        if source.lower() != "clipboard":
            _save_bookmark(source, title, start_idx, len(chunks), chunk_chars)
        if speak == "local":
            tts_res = _core()._tts().SPEAKER.speak(chunks[start_idx], voice=_local_tts_voice())
            if "error" in tts_res:
                return tts_res
            return {
                "status": "speaking_local",
                "engine": tts_res.get("engine", ""),
                "title": title,
                "mode": mode,
                "chunk": start_idx + 1,
                "total_chunks": len(chunks),
                "has_more": start_idx + 1 < len(chunks),
                "note": "Local TTS is reading this passage aloud on the computer. Confirm in a few words; do not read the passage yourself.",
            }
        return {
            "status": "reading",
            "title": title,
            "mode": mode,
            "chunk": start_idx + 1,
            "total_chunks": len(chunks),
            "has_more": start_idx + 1 < len(chunks),
            "text": chunks[start_idx],
            "note": "Read this passage aloud naturally. Pause at the end and wait for the user to say continue, stop, or skip.",
        }

    with _READER_LOCK:
        book = _READER_STATE.get(scope)

    if book is None:
        bm = _load_bookmarks()
        last_src = bm.get("last") or ""
        if last_src:
            saved = (bm.get("books") or {}).get(last_src) or {}
            saved_chars = max(300, min(int(saved.get("chars") or _READER_DEFAULT_CHARS), 3000))
            try:
                title, full_text = _load_story_source(last_src, project_root)
                chunks = _split_chunks(full_text, saved_chars)
                if chunks:
                    saved_idx = max(0, min(int(saved.get("index", 0)), len(chunks) - 1))
                    book = {"source": last_src, "title": title, "chunks": chunks, "index": saved_idx, "chars": saved_chars}
                    with _READER_LOCK:
                        _READER_STATE[scope] = book
            except Exception:
                book = None

    if not book:
        return {"error": "Nothing is open to read yet. Pass a file path, web URL, 'clipboard', or action='list'."}

    with _READER_LOCK:
        chunks = book["chunks"]
        idx = int(book["index"])
        if action == "status":
            return {
                "status": "bookmarked",
                "title": book["title"],
                "source": book["source"],
                "chunk": idx + 1,
                "total_chunks": len(chunks),
                "has_more": idx + 1 < len(chunks),
            }
        if action == "next":
            if idx + 1 >= len(chunks):
                return {
                    "status": "finished",
                    "title": book["title"],
                    "chunk": len(chunks),
                    "total_chunks": len(chunks),
                    "has_more": False,
                    "note": "Reached the end of this source.",
                }
            idx += 1
            book["index"] = idx
        elif action == "previous":
            idx = max(0, idx - 1)
            book["index"] = idx
        elif action == "start":
            idx = 0
            book["index"] = 0
        elif action == "resume":
            pass
        else:
            return {"error": "action must be start, resume, next, previous, status, or list."}
        text = chunks[idx]
        total = len(chunks)
        title = book["title"]
        src_name = book["source"]
        c_size = int(book.get("chars") or chunk_chars)

    if src_name.lower() != "clipboard":
        _save_bookmark(src_name, title, idx, total, c_size)
    if speak == "local":
        tts_res = _core()._tts().SPEAKER.speak(text, voice=_local_tts_voice())
        if "error" in tts_res:
            return tts_res
        return {
            "status": "speaking_local",
            "engine": tts_res.get("engine", ""),
            "title": title,
            "chunk": idx + 1,
            "total_chunks": total,
            "has_more": idx + 1 < total,
            "note": "Local TTS is reading this passage aloud on the computer. Confirm briefly; do not read it yourself.",
        }
    return {
        "status": "reading",
        "title": title,
        "chunk": idx + 1,
        "total_chunks": total,
        "has_more": idx + 1 < total,
        "text": text,
        "note": "Read this passage aloud naturally. Pause at the end and wait for the user.",
    }


# ── Clipboard, Active Window & Local Desktop Timers ─────────────────────────────────────────────

_SECRET_CLIP_RE = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{30,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY)",
    re.I,
)


def _get_clipboard_text() -> str:
    if os.name == "nt":
        CF_UNICODETEXT = 13
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.GetClipboardData.restype = ctypes.c_void_p
        if not user32.OpenClipboard(0):
            raise RuntimeError("Clipboard is busy.")
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    if sys.platform == "darwin":
        return subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3, check=True).stdout
    for cmd in (["wl-paste", "--no-newline"], ["xclip", "-o", "-selection", "clipboard"]):
        if shutil.which(cmd[0]):
            return subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=True).stdout
    raise RuntimeError("No clipboard utility found on this OS.")


def read_clipboard(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Read plain text currently copied to the user's clipboard (secret-guarded)."""
    try:
        text = _get_clipboard_text()
    except Exception as exc:
        return {"error": f"Could not read clipboard: {exc}"}
    text = str(text or "").strip()
    if not text:
        return {"status": "empty", "text": ""}
    if _SECRET_CLIP_RE.search(text):
        return {"refused": True, "layer": "secrets", "reason": "clipboard looks like a key or secret"}
    limit = 4000
    truncated = len(text) > limit
    return {"status": "ok", "chars": len(text), "truncated": truncated, "text": text[:limit]}


def _get_active_window_title() -> str:
    if os.name == "nt":
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    if sys.platform == "darwin":
        out = subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to get name of first process whose frontmost is true'],
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout
        return out.strip()
    if shutil.which("xdotool"):
        return subprocess.run(["xdotool", "getactivewindow", "getwindowname"], capture_output=True, text=True, timeout=3, check=True).stdout.strip()
    return ""


def active_window(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Return the title of the currently focused desktop window (<5ms, no screenshot)."""
    try:
        title = _get_active_window_title()
    except Exception as exc:
        return {"error": f"Could not read active window: {exc}"}
    return {"status": "ok", "title": title or "(none)"}


_TIMER_LOCK = threading.Lock()
_TIMERS: dict[str, dict[str, Any]] = {}
_TIMERS_RESTORED = False
def _default_timer_path() -> Path:
    """Keep persisted reminders alongside the active HARK user profile."""
    return resolve_user_paths().root / "timers.json"


_TIMER_FILE: Optional[Path] = None


def _save_timers_locked() -> None:
    """Persist pending timers so a gateway restart cannot silently swallow them."""
    rows = [
        {"id": tid, "label": t["label"], "ends_at": t["ends_at"]}
        for tid, t in _TIMERS.items() if not t["fired"]
    ]
    timer_file = _TIMER_FILE or _default_timer_path()
    try:
        timer_file.parent.mkdir(parents=True, exist_ok=True)
        timer_file.write_text(json.dumps(rows), encoding="utf-8")
    except OSError:
        pass


def _tts_muted() -> bool:
    """A test run must not speak or beep; hark_tts owns the same rule."""
    try:
        return bool(_core()._tts()._muted())
    except Exception:
        return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _notify_timer(label: str, seconds: float = 0) -> dict[str, Any]:
    """Alert the user a timer fired: speak the label, beep only if speech failed."""
    thai = bool(re.search(r"[\u0E00-\u0E7F]", label))
    spoken = f"หมดเวลาแล้ว {label}" if thai else f"Timer finished. {label}"
    result: dict[str, Any] = {"label": label, "seconds": round(seconds)}
    try:
        _core().PROGRESS_BUS.emit("timer", "fired", label, status="done", meta={"label": label, "seconds": round(seconds)})
    except Exception:
        pass
    try:
        # A reminder must never wait out the full reading retry budget.
        tts_res = _core()._tts().SPEAKER.speak(spoken, voice=_local_tts_voice(), attempts=1, timeout=8)
    except Exception as exc:
        tts_res = {"error": f"{type(exc).__name__}: {exc}"}
    if "error" in tts_res:
        result["speech_error"] = tts_res["error"]
        if os.name == "nt" and not _tts_muted():
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:
                pass
    else:
        result["engine"] = tts_res.get("engine", "")
    return result


def _schedule_locked(tid: str, label: str, ends_at: float, secs: float) -> None:
    def _fire() -> None:
        with _TIMER_LOCK:
            rec = _TIMERS.get(tid)
            if rec:
                rec["fired"] = True
            _save_timers_locked()
        _notify_timer(label, secs)

    handle = threading.Timer(max(0.0, secs), _fire)
    handle.daemon = True
    _TIMERS[tid] = {"label": label, "ends_at": ends_at, "fired": False, "handle": handle}
    handle.start()


def _restore_timers() -> dict[str, int]:
    """Re-arm timers saved before a restart; announce ones that expired while down."""
    try:
        rows = json.loads((_TIMER_FILE or _default_timer_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"restored": 0, "missed": 0}
    restored = missed = 0
    for row in rows if isinstance(rows, list) else []:
        try:
            tid, label, ends_at = str(row["id"]), str(row["label"])[:120], float(row["ends_at"])
        except (KeyError, TypeError, ValueError):
            continue
        left = ends_at - time.time()
        with _TIMER_LOCK:
            if left < 1:
                _TIMERS[tid] = {"label": label, "ends_at": ends_at, "fired": True,
                                "handle": threading.Timer(0, lambda: None)}
                missed += 1
            else:
                _schedule_locked(tid, label, ends_at, left)
                restored += 1
        if left < 1:
            late = threading.Timer(0.5, lambda l=label, s=-left: _notify_timer(l, s))
            late.daemon = True
            late.start()
    with _TIMER_LOCK:
        _save_timers_locked()
    return {"restored": restored, "missed": missed}


def set_timer(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Set, list, or cancel a local desktop countdown reminder (no iPhone required)."""
    action = str(args.get("action") or "set").strip().lower()
    if action == "list":
        now = time.time()
        with _TIMER_LOCK:
            for tid in [k for k, v in _TIMERS.items() if v["fired"] and now - v["ends_at"] > 300]:
                _TIMERS.pop(tid, None)
            rows = [
                {
                    "id": tid,
                    "label": t["label"],
                    "fired": bool(t["fired"]),
                    "seconds_left": max(0, round(t["ends_at"] - now)),
                }
                for tid, t in _TIMERS.items()
            ]
        return {"status": "ok", "timers": rows}

    if action == "cancel":
        tid = str(args.get("timer_id") or "").strip()
        with _TIMER_LOCK:
            target = _TIMERS.pop(tid, None) if tid else None
            if target is None and not tid and len(_TIMERS) == 1:
                tid, target = _TIMERS.popitem()
            if target:
                _save_timers_locked()
        if not target:
            return {"error": "No matching timer to cancel."}
        target["handle"].cancel()
        return {"status": "cancelled", "id": tid, "label": target["label"]}

    # action == "set"
    try:
        secs = float(args.get("seconds") or 0) + float(args.get("minutes") or 0) * 60.0
    except (TypeError, ValueError):
        return {"error": "Provide seconds or minutes as a number."}
    if secs < 1 or secs > 86400:
        return {"error": "Timer must be between 1 second and 24 hours."}
    label = str(args.get("label") or "Reminder").strip()[:120] or "Reminder"
    tid = f"t-{os.urandom(3).hex()}"
    ends_at = time.time() + secs
    with _TIMER_LOCK:
        _schedule_locked(tid, label, ends_at, secs)
        _save_timers_locked()
    return {"status": "set", "id": tid, "label": label, "seconds": round(secs)}


_UI_TREE_PS = r"""
param([string]$ArgFile)
$cfg = Get-Content -Raw -Encoding UTF8 $ArgFile | ConvertFrom-Json
$limit = [int]$cfg.limit
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HarkWin32 {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
}
"@
$hwnd = [HarkWin32]::GetForegroundWindow()
if ($hwnd -eq [IntPtr]::Zero) { '[]'; exit 0 }
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if ($null -eq $root) { '[]'; exit 0 }
$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$wanted = @('Button','Text','Edit','TabItem','MenuItem','Hyperlink','ListItem','Document')
$out = New-Object System.Collections.Generic.List[object]
foreach ($el in $all) {
    if ($out.Count -ge $limit) { break }
    try {
        $cur = $el.Current
        if ($cur.IsOffscreen -or $cur.IsPassword) { continue }
        $role = $cur.ControlType.ProgrammaticName -replace '^ControlType\.',''
        if ($wanted -notcontains $role) { continue }
        $name = [string]$cur.Name
        if ([string]::IsNullOrWhiteSpace($name)) { continue }
        $name = ($name -replace '\s+',' ').Trim()
        if ($name.Length -gt 120) { $name = $name.Substring(0, 120) }
        $out.Add([pscustomobject]@{ role = $role; name = $name })
    } catch {}
}
ConvertTo-Json -Compress -InputObject @($out | ForEach-Object { $_ }) -Depth 3
"""


def _clean_tree(rows: Any, limit: int) -> list[dict[str, str]]:
    """Visible, non-secret elements, one per role+name."""
    clean: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        role = str(row.get("role") or "")[:30]
        name = str(row.get("name") or "").strip()[:120]
        if not name or _SECRET_CLIP_RE.search(name):
            continue
        key = (role, name)
        if key not in seen:
            seen.add(key)
            item = {"role": role, "name": name}
            ident = str(row.get("id") or "").strip()[:80]
            if ident:
                item["id"] = ident
            clean.append(item)
    return clean[:limit]


def _get_active_ui_tree(limit: int = 40) -> dict[str, Any]:
    """Read visible, non-password UI elements of the focused window via Windows UI Automation."""
    title = _get_active_window_title()
    if os.name != "nt":
        return {"window": title or "(none)", "elements": [], "note": "UI tree reading is Windows-only; use look for vision."}
    limit = max(5, min(int(limit), 80))
    worker = _uia()
    if worker is not None:
        out = worker.inspect(limit=limit)
        if out.get("ok"):
            clean = _clean_tree(out.get("elements"), limit)
            return {"window": title or "(none)", "elements": clean, "count": len(clean), "via": "worker"}
        # A dead worker is replaced on the next call; this one still answers from a fresh process.
    payload = {"limit": limit}
    raw = _ps_file(_UI_TREE_PS, payload, timeout=15.0)
    if isinstance(raw, dict) and "error" in raw:
        return {"window": title or "(none)", "elements": [], "error": raw["error"]}
    clean = _clean_tree(raw, limit)
    return {"window": title or "(none)", "elements": clean, "count": len(clean)}
def _ps_file(script_body: str, payload: dict[str, Any], timeout: float = 15.0) -> Any:
    """Run a PowerShell script file with a JSON payload, sidestepping CP874 quoting damage.

    Windows PowerShell 5.1 writes stdout in the console code page (CP874 here), which turns
    Thai UI labels into replacement characters, so the child is told to emit UTF-8.
    """
    tmp = Path(tempfile.mkdtemp(prefix="hark-ps-"))
    try:
        ps1 = tmp / "run.ps1"
        argf = tmp / "args.json"
        # param() must stay the script's first statement, so the encoding lines go right after it.
        utf8 = ("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n")
        body = script_body
        stripped = body.lstrip()
        if stripped.startswith("param"):
            lead = body[:len(body) - len(stripped)]
            head, sep, rest = stripped.partition("\n")
            body = lead + head + sep + utf8 + rest
        else:
            body = utf8 + body
        ps1.write_text(body, encoding="utf-8-sig")
        argf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(ps1), str(argf)],
            capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            return {"error": (proc.stderr or "PowerShell returned nothing").strip()[:400]}
        try:
            return json.loads(raw.splitlines()[-1])
        except ValueError:
            return {"error": raw[:400]}
    except subprocess.TimeoutExpired:
        return {"error": f"PowerShell timed out after {timeout:.0f}s"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_CLICK_PS = r"""
param([string]$ArgFile)
$cfg = Get-Content -Raw -Encoding UTF8 $ArgFile | ConvertFrom-Json
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HarkInput {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, int dx, int dy, int data, UIntPtr extra);
}
"@
if ($cfg.x -ne $null -and $cfg.y -ne $null) {
  [HarkInput]::SetCursorPos([int]$cfg.x, [int]$cfg.y) | Out-Null
  [HarkInput]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
  [HarkInput]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
  @{ status = 'clicked'; via = 'point'; x = [int]$cfg.x; y = [int]$cfg.y } | ConvertTo-Json -Compress
  exit 0
}
$hwnd = [HarkInput]::GetForegroundWindow()
if ($hwnd -eq [IntPtr]::Zero) { @{ error = 'no foreground window' } | ConvertTo-Json -Compress; exit 0 }
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if ($null -eq $root) { @{ error = 'window has no accessibility tree' } | ConvertTo-Json -Compress; exit 0 }
$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$want = [string]$cfg.name
$wantRole = [string]$cfg.role
$found = New-Object System.Collections.Generic.List[object]
$exact = New-Object System.Collections.Generic.List[object]
$prefix = New-Object System.Collections.Generic.List[object]
$loose = New-Object System.Collections.Generic.List[object]
foreach ($el in $all) {
  try {
    $cur = $el.Current
    if ($cur.IsOffscreen -or $cur.IsPassword) { continue }
    $role = $cur.ControlType.ProgrammaticName -replace '^ControlType\.',''
    $nm = [string]$cur.Name
    if ([string]::IsNullOrWhiteSpace($nm)) { continue }
    if ($wantRole -and $role -ne $wantRole) { continue }
    if (-not $want) { $loose.Add($el); continue }
    $nm = $nm.Trim()
    if ([string]::Equals($nm, $want, [StringComparison]::OrdinalIgnoreCase)) { $exact.Add($el) }
    elseif ($nm.StartsWith($want, [StringComparison]::OrdinalIgnoreCase)) { $prefix.Add($el) }
    elseif ($nm.IndexOf($want, [StringComparison]::OrdinalIgnoreCase) -ge 0) { $loose.Add($el) }
  } catch {}
}
# Exact label first, then prefix, then a loose substring: "File" must not resolve to "Profiles".
foreach ($bucket in @($exact, $prefix, $loose)) {
  foreach ($el in $bucket) { $found.Add($el) }
}
if ($found.Count -eq 0) {
  @{ error = "no visible control matched name='$want' role='$wantRole'"; matched = 0 } | ConvertTo-Json -Compress
  exit 0
}
$idx = [int]$cfg.index
if ($idx -lt 0 -or $idx -ge $found.Count) { $idx = 0 }
$target = $found[$idx]
# Read identity before acting: Invoke() often destroys the element, so reading after gives ''.
$cur = $target.Current
$hitName = [string]$cur.Name
$hitRole = $cur.ControlType.ProgrammaticName -replace '^ControlType\.',''
$via = ''
try {
  $pat = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
  $pat.Invoke()
  $via = 'invoke'
} catch {
  try {
    $sel = $target.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
    $sel.Select()
    $via = 'select'
  } catch {
    $r = $cur.BoundingRectangle
    if ($r.IsEmpty -or $r.Width -le 0 -or $r.Height -le 0) {
      @{ error = 'control has no invoke pattern and no clickable bounds' } | ConvertTo-Json -Compress
      exit 0
    }
    $cx = [int]($r.X + $r.Width / 2)
    $cy = [int]($r.Y + $r.Height / 2)
    [HarkInput]::SetCursorPos($cx, $cy) | Out-Null
    [HarkInput]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [HarkInput]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    $via = 'mouse'
  }
}
@{ status = 'clicked'; via = $via; name = $hitName; role = $hitRole; matched = $found.Count } | ConvertTo-Json -Compress
"""

_SCROLL_PS = r"""
param([string]$ArgFile)
$cfg = Get-Content -Raw -Encoding UTF8 $ArgFile | ConvertFrom-Json
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class HarkWheel {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, int dx, int dy, int data, UIntPtr extra);
}
"@
if ($cfg.x -ne $null -and $cfg.y -ne $null) { [HarkWheel]::SetCursorPos([int]$cfg.x, [int]$cfg.y) | Out-Null }
$dir = ([string]$cfg.direction).ToLower()
$notches = [int]$cfg.amount
if ($notches -lt 1) { $notches = 3 }
if ($notches -gt 50) { $notches = 50 }
if ($dir -eq 'up') { $data = 120 * $notches }
elseif ($dir -eq 'down') { $data = -120 * $notches }
elseif ($dir -eq 'left') { $data = 120 * $notches }
elseif ($dir -eq 'right') { $data = -120 * $notches }
else { @{ error = "direction must be up, down, left, or right" } | ConvertTo-Json -Compress; exit 0 }
$flag = 0x0800
if ($dir -eq 'left' -or $dir -eq 'right') { $flag = 0x01000 }
[HarkWheel]::mouse_event($flag, 0, 0, $data, [UIntPtr]::Zero)
@{ status = 'scrolled'; direction = $dir; amount = $notches } | ConvertTo-Json -Compress
"""


def desktop_click(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Click a visible control in the focused window by its accessible name (no screenshot)."""
    if os.name != "nt":
        return {"error": "Desktop clicking is Windows-only."}
    name = str(args.get("name") or "").strip()[:120]
    role = str(args.get("role") or "").strip()[:30]
    element_id = str(args.get("id") or "").strip()[:80]
    x, y = args.get("x"), args.get("y")
    has_point = isinstance(x, (int, float)) and isinstance(y, (int, float))
    if not name and not has_point and not element_id:
        return {"error": "Give the control's visible name or id, or x and y to click a point."}
    try:
        index = int(args.get("index") or 0)
    except (TypeError, ValueError):
        index = 0
    payload: dict[str, Any] = {"name": name, "role": role, "index": index, "id": element_id}
    if has_point:
        payload.update({"x": int(x), "y": int(y)})
    elif index == 0:
        # The persistent worker verifies the click; a one-shot process only reports that it ran.
        worker = _uia()
        if worker is not None:
            out = worker.invoke(None, name, role, verify=True, element_id=element_id)
            if out.get("ok"):
                res = {"status": "clicked", "name": out.get("name") or name, "role": role,
                       "via": out.get("via") or "invoke", "verification": out.get("verification")}
                changed = (out.get("verification") or {}).get("changed")
                if changed is False:
                    res["note"] = ("The window looks unchanged after the click. Check with "
                                   "desktop_context what='ui' or look before clicking again.")
                return res
            # A worker timeout/error is ambiguous: Windows may have received the click
            # before the response was lost. Replaying through a one-shot process could
            # submit/pay/delete twice, so fail closed instead of retrying the side effect.
            return {"error": str(out.get("error") or
                                 "UI Automation could not confirm the click; it was not retried."),
                    "code": "desktop_action_not_confirmed", "via": "uia_worker",
                    "retry_safe": False}
    return _ps_file(_CLICK_PS, payload)


def desktop_scroll(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Scroll the focused window's content without a screenshot."""
    if os.name != "nt":
        return {"error": "Desktop scrolling is Windows-only."}
    direction = str(args.get("direction") or "down").strip().lower()
    if direction not in {"up", "down", "left", "right"}:
        return {"error": "direction must be up, down, left, or right."}
    try:
        amount = int(args.get("amount") or 3)
    except (TypeError, ValueError):
        amount = 3
    payload: dict[str, Any] = {"direction": direction, "amount": amount}
    x, y = args.get("x"), args.get("y")
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        payload.update({"x": int(x), "y": int(y)})
    return _ps_file(_SCROLL_PS, payload)


def desktop_context(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Universal fast desktop sensing (no screenshot): window, clipboard, time, ui tree, or all."""
    what = str(args.get("what") or "all").strip().lower()
    if what == "window":
        res = active_window({})
        return {"status": "ok", "window": res.get("title", "(none)")} if "error" not in res else res
    if what == "clipboard":
        return read_clipboard({})
    if what == "time":
        import datetime as _dt
        return {"status": "ok", "time": _dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M:%S %Z")}
    if what == "ui":
        try:
            tree = _get_active_ui_tree(int(args.get("limit") or 40))
        except Exception as exc:
            return {"error": f"Could not inspect UI tree: {exc}"}
        return {"status": "ok", **tree}
    if what == "all":
        import datetime as _dt
        win = active_window({})
        clip = read_clipboard({})
        if clip.get("refused"):
            clip_preview, clip_chars = "[redacted secret]", 0
        elif clip.get("error"):
            clip_preview, clip_chars = "", 0
        else:
            raw_clip = str(clip.get("text") or "")
            clip_preview = raw_clip[:120] + ("…" if len(raw_clip) > 120 else "")
            clip_chars = len(raw_clip)
        return {
            "status": "ok",
            "window": win.get("title", "(none)"),
            "clipboard_preview": clip_preview,
            "clipboard_chars": clip_chars,
            "time": _dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M"),
        }
    return {"error": "what must be all, window, clipboard, ui, or time."}


def _emit_progress(kind: str, step: str, detail: str = "", pct: Optional[float] = None,
                   status: str = "working", meta: Optional[dict[str, Any]] = None) -> None:
    core = _core()
    bus = getattr(core, "PROGRESS_BUS", None) if core is not None else None
    if bus is not None:
        try:
            bus.emit(kind, step, detail, pct=pct, status=status, meta=meta)
        except Exception:
            pass


def ask_web(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Universal web Q&A: search the web via Gemini Grounding OR read and answer about a specific URL."""
    query = str(args.get("query") or "").strip()[:500]
    raw_url = str(args.get("url") or "").strip()
    if not query and not raw_url:
        return {"error": "query or url is required"}
    core = _core()
    pool_mod = core._pool()
    fallback_key, _ = core.resolve_api_key()
    system = (
        "Answer accurately in 2-4 concise spoken sentences in the same language as the user. "
        "No markdown, no bullet symbols, no raw URLs."
    )

    if raw_url:
        _emit_progress("web", "🔍 กำลังค้นหา...", raw_url, pct=20)
        try:
            url = _validate_http_url(raw_url)
            title, page_text = _fetch_url_text(url)
        except Exception as exc:
            _emit_progress("web", "❌ ดึงหน้าเว็บไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
            return {"error": f"Could not fetch URL: {exc}"}
        _emit_progress("web", "📄 กำลังสรุป...", title or url, pct=65)
        prompt = f"Page title: {title}\nQuestion: {query or 'Summarise the main points of this page.'}\n\nContent:\n{page_text[:10000]}"
        try:
            out = pool_mod.generate_text(
                prompt,
                models=pool_mod.FAST_TEXT_LADDER,
                google_search=False,
                system=system,
                max_tokens=360,
                timeout=15,
                fallback_key=fallback_key or "",
            )
        except Exception as exc:
            _emit_progress("web", "❌ สรุปหน้าเว็บไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
            return {"error": f"Page summary failed: {exc}"}
        if not out.get("text"):
            return {"error": "No answer came back from page summary."}
        _emit_progress("web", "✅ ได้ข้อมูลแล้ว", title or url, pct=100, status="done")
        return {"answer": out["text"], "sources": [title or url], "model": out.get("model") or ""}

    _emit_progress("web", "🔍 กำลังค้นหา...", query, pct=20)
    grounded = None
    grounded_error = ""
    pool_inst = getattr(pool_mod, "POOL", None)
    grounding_cooling = bool(
        pool_inst is not None and callable(getattr(pool_inst, "is_grounding_cooling", None))
        and pool_inst.is_grounding_cooling()
    )
    if not grounding_cooling:
        try:
            grounded = pool_mod.generate_text(
                query,
                models=pool_mod.SEARCH_LADDER,
                google_search=True,
                system=system,
                max_tokens=320,
                timeout=15,
                fallback_key=fallback_key or "",
            )
        except Exception as exc:
            grounded_error = str(exc)
    else:
        grounded_error = "Search grounding cooling down"
    if grounded and grounded.get("text"):
        _emit_progress("web", "📄 กำลังสรุป...", query, pct=75)
        _emit_progress("web", "✅ ได้ข้อมูลแล้ว", query, pct=100, status="done")
        return {
            "answer": grounded["text"],
            "sources": grounded.get("sources") or [],
            "model": grounded.get("model") or "",
        }

    # Grounding is unavailable or cooling down, so search snippets directly and summarise.
    try:
        hits = _search_snippets(query)
    except Exception as exc:
        _emit_progress("web", "❌ ค้นหาไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
        details = [f"search fallback: {str(exc)[:240]}"]
        if grounded_error:
            details.append(f"grounding: {grounded_error[:240]}")
        return {"error": "Web lookup failed (" + "; ".join(details) + ")."}
    if not hits:
        _emit_progress("web", "❌ ไม่พบข้อมูล", query, pct=100, status="error")
        return {"error": f"Web lookup failed: {grounded_error or 'no results'}"}
    _emit_progress("web", "📄 กำลังสรุป...", f"{len(hits)} แหล่งข้อมูล", pct=65)
    listing = "\n".join(f"- {h['title']}: {h['snippet']} ({h['url']})" for h in hits)
    try:
        out = pool_mod.generate_text(
            f"Search results:\n{listing}\n\nQuestion: {query}",
            models=pool_mod.FAST_TEXT_LADDER,
            google_search=False,
            system=system,
            max_tokens=320,
            timeout=20,
            fallback_key=fallback_key or "",
        )
    except Exception as exc:
        _emit_progress("web", "❌ สรุปข้อมูลไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
        return {"error": f"Web lookup failed: {exc}"}
    if not out.get("text"):
        return {"error": "No answer came back from web lookup."}
    _emit_progress("web", "✅ ได้ข้อมูลแล้ว", query, pct=100, status="done")
    return {"answer": out["text"], "sources": [h["url"] for h in hits[:3]],
            "model": out.get("model") or "", "via": "search"}


def _search_snippets(query: str, limit: int = 6) -> list[dict[str, str]]:
    """DuckDuckGo lite results as title/url/snippet, for when Gemini grounding is unavailable."""
    q = urllib.parse.quote(str(query or "")[:300])
    req = urllib.request.Request(f"https://lite.duckduckgo.com/lite/?q={q}",
                                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = resp.read(_READER_MAX_BYTES).decode("utf-8", "replace")
    links = re.findall(r"<a[^>]*href=\"([^\"]+)\"[^>]*class='result-link'[^>]*>(.*?)</a>", body, re.S)
    snips = re.findall(r"class='result-snippet'[^>]*>(.*?)</td>", body, re.S)
    hits: list[dict[str, str]] = []
    for (href, title), snippet in zip(links, snips):
        redirect = re.search(r"uddg=([^&]+)", href)
        hits.append({
            "title": _plain(title),
            "url": urllib.parse.unquote(redirect.group(1)) if redirect else href,
            "snippet": _plain(snippet)[:400],
        })
        if len(hits) >= limit:
            break
    return [h for h in hits if h["snippet"]]


def _plain(fragment: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", " ", fragment or "")).strip()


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


def _local_mcp_tier(args: dict[str, Any], _context: dict[str, Any]) -> int:
    """MCP calls can perform arbitrary actions; only listing is safe unattended."""
    return 0 if str(args.get("action") or "list").strip().lower() == "list" else 4


def local_mcp(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Standalone local MCP client: list configured stdio MCP servers/tools or call one."""
    core = _core()
    mcp_mod = core._mcp()
    home = core._home()
    action = str(args.get("action") or "list").strip().lower()
    server = str(args.get("server") or "").strip()
    if action == "list":
        return mcp_mod.list_server_tools(server, home_dir=home)
    if action == "call":
        tool = str(args.get("tool") or "").strip()
        raw_args = args.get("arguments")
        if isinstance(raw_args, str) and raw_args.strip():
            try:
                parsed_args = json.loads(raw_args)
            except ValueError:
                return {"error": "arguments must be a valid JSON object."}
        elif isinstance(raw_args, dict):
            parsed_args = raw_args
        else:
            parsed_args = {}
        return mcp_mod.call_server_tool(server, tool, parsed_args, home_dir=home)
    if action == "add":
        raw_args = args.get("args")
        if isinstance(raw_args, str):
            raw_args = [part for part in raw_args.replace(",", " ").split() if part]
        raw_env = args.get("env")
        return mcp_mod.add_mcp_server(
            str(args.get("name") or server),
            str(args.get("command") or ""),
            raw_args if isinstance(raw_args, list) else [],
            raw_env if isinstance(raw_env, dict) else {},
            home_dir=home,
            url=str(args.get("url") or ""),
            auth=str(args.get("auth") or ""),
        )
    if action == "remove":
        return mcp_mod.remove_mcp_server(str(args.get("name") or server), home_dir=home)
    if action in ("enable", "disable"):
        return mcp_mod.set_mcp_enabled(str(args.get("name") or server), action == "enable", home_dir=home)
    return {"error": "action must be list, call, add, remove, enable, or disable."}


# ── Canonical v3 Tools: files, shell, act, screen, mission, evolve ──────────────────────────────

def _ensure_hark_pkg() -> None:
    root = str(Path(__file__).resolve().parent)
    if root not in sys.path:
        sys.path.insert(0, root)


_ensure_hark_pkg()
from hark.tools.desktop import MouseGuard as _MouseGuard  # noqa: E402

MOUSE_GUARD = _MouseGuard()

_UIA_WORKER: Any = None
_UIA_LOCK = threading.Lock()


def _uia() -> Any:
    """One persistent UI Automation worker per process; None where it cannot run."""
    global _UIA_WORKER
    if os.name != "nt":
        return None
    if _UIA_WORKER is None:
        with _UIA_LOCK:
            if _UIA_WORKER is None:
                from hark.tools.desktop import _UiaWorker

                _UIA_WORKER = _UiaWorker()
    return _UIA_WORKER


def _verify_written(_args: dict[str, Any], result: dict[str, Any], _ctx: dict[str, Any]) -> Optional[dict[str, Any]]:
    """A write is done when the text on disk hashes to what the writer said it wrote."""
    if result.get("status") != "applied" or not result.get("digest"):
        return None
    import hashlib

    try:
        actual = hashlib.sha256(Path(str(result.get("path") or "")).read_text(
            encoding="utf-8", errors="replace").encode("utf-8")).hexdigest()
    except OSError as exc:
        return {"ok": False, "error": f"could not re-read the file: {exc}"}
    return {"ok": actual == result["digest"], "digest_matches": actual == result["digest"]}


def _files_tier(args: dict[str, Any], _context: dict[str, Any]) -> int:
    """Reads are automatic; writes park via Step 5b with a diff preview; undo is click-only."""
    action = str(args.get("action") or "list").strip().lower()
    # "edit" is an accepted alias for write with mode="edit" (see v3_files).
    if action in {"list", "find", "read", "grep", "write", "edit"}:
        return 0
    if action == "undo":
        return 4
    return 4


def _heal_into_project(raw_path: str, ctx: dict[str, Any]) -> tuple[str, list[str]]:
    """A project-relative path that misses at the root is tried inside each project folder."""
    root = str(ctx.get("project_root") or "").strip()
    if not root or Path(raw_path).is_absolute():
        return "", []
    base = Path(root)
    try:
        if not base.is_dir():
            return "", []
    except OSError:
        return "", []
    hits: list[str] = []
    for child in sorted(base.iterdir()):
        try:
            if not child.is_dir() or child.is_symlink():
                continue
            cand = child / raw_path
            if cand.exists():
                hits.append(str(cand))
        except OSError:
            continue
    if not hits:
        return "", []
    # Several projects carry the same relative path (review copies): take the one edited last.
    def _mtime(p: str) -> float:
        try:
            return Path(p).stat().st_mtime
        except OSError:
            return 0.0

    hits.sort(key=_mtime, reverse=True)
    return hits[0], hits[1:5]


def v3_files(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Canonical v3 multi-root file tool backed by hark.tools.files."""
    _ensure_hark_pkg()
    from hark.tools import files as fs_mod

    core = _core()
    settings = core.load_settings() if core is not None else {}
    ctx = dict(context or {})
    if core is not None and not ctx.get("project_root"):
        pr = core._project_root()
        if pr is not None:
            ctx["project_root"] = str(pr)
    ctx.setdefault("fs_access_mode", str(settings.get("fs_access_mode") or "user_home"))
    action = str(args.get("action") or "list").strip().lower()
    # Model-facing alias: files(action="edit", old=..., new=...) means an
    # exact-text edit of an existing file == write with mode="edit". The
    # tool schema only advertises "write", so this alias never shows up in
    # declarations, but the live model calls "edit" often enough that the
    # hard error (and its Tier-4 parking) was pure friction.
    if action == "edit":
        action = "write"
        args = {**args, "mode": str(args.get("mode") or "edit").strip().lower() or "edit"}
    raw_path = str(args.get("path") or "").strip()
    healed_from: Optional[str] = None
    fuzzy_suggestions: list[str] = []
    if raw_path and action in {"list", "find", "read", "grep"} and ctx.get("project_root"):
        pr_path = Path(str(ctx["project_root"]))
        cand = Path(raw_path)
        if not cand.is_absolute() and not (pr_path / cand).exists():
            from hark.tools.self_inspect import resolve_fuzzy_workspace_path
            dct = core.get_evolution_engine().load_dictionary() if core is not None else {}
            resolved, fuzzy_suggestions = resolve_fuzzy_workspace_path(raw_path, pr_path, dictionary=dct)
            if resolved is not None:
                healed_from = raw_path
                raw_path = str(resolved)
            else:
                healed, options = _heal_into_project(raw_path, ctx)
                if healed:
                    healed_from = raw_path
                    raw_path = healed
                    fuzzy_suggestions = options
    _emit_progress("files", f"files.{action}", str(raw_path or args.get("pattern") or ""), pct=30)

    if action == "list":
        res = fs_mod.fs_list(
            path=raw_path,
            depth=int(args.get("depth") or 2),
            include_hidden=bool(args.get("include_hidden", False)),
            ctx=ctx,
            offset=int(args.get("offset") or 0),
        )
    elif action == "find":
        res = fs_mod.fs_find(
            pattern=str(args.get("pattern") or ""),
            root=str(raw_path or args.get("root") or ""),
            limit=int(args.get("limit") or 40),
            ctx=ctx,
            content=bool(args.get("content", True)),
        )
    elif action == "read":
        res = fs_mod.fs_read(
            path=raw_path,
            offset=int(args.get("offset") or 1),
            limit=int(args.get("limit") or 400),
            ctx=ctx,
        )
    elif action == "grep":
        res = fs_mod.fs_grep(
            pattern=str(args.get("pattern") or ""),
            root=str(raw_path or args.get("root") or ""),
            glob=str(args.get("glob") or "*"),
            ignore_case=bool(args.get("ignore_case", True)),
            limit=int(args.get("limit") or 30),
            ctx=ctx,
        )
    elif action == "write":
        mode = str(args.get("mode") or "edit").strip().lower()
        old_txt = str(args.get("old") or "")
        new_txt = str(args.get("new") or "")
        edits = args.get("edits") if isinstance(args.get("edits"), list) else None
        res = fs_mod.fs_write(
            path=str(args.get("path") or ""),
            mode=mode,
            old=old_txt,
            new=new_txt,
            edits=edits,
            ctx=ctx,
        )
        if res.get("status") == "needs_approval":
            # The pipeline parks this; the digest rides along so a stale file is still caught.
            res = {**res,
                   "summary": f"Write {Path(str(res.get('path') or args.get('path') or '')).name} ({mode})",
                   "detail": str(res.get("diff") or ""),
                   "approval_ctx": {"expected_digest": res.get("digest")}}
    elif action == "undo":
        res = fs_mod.fs_undo(path=str(args.get("path") or ""), ctx=ctx)
    else:
        return {"error": "files action must be list, find, read, grep, write, or undo (edit is accepted as write with mode=edit)."}

    if isinstance(res, dict):
        if healed_from and "error" not in res:
            res = {**res, "resolved_from": healed_from}
            if fuzzy_suggestions:
                res["other_matches"] = fuzzy_suggestions
        elif "error" in res and fuzzy_suggestions:
            res = {**res, "suggestions": fuzzy_suggestions, "error": f"{res['error']} Did you mean: {', '.join(fuzzy_suggestions)}?"}

    _emit_progress("files", f"files.{action}", "done", pct=100, status="error" if "error" in res else "done")
    return res


def _shell_tier(args: dict[str, Any], _ctx: dict[str, Any]) -> int:
    """A shell command is as risky as what it does; the pipeline parks it above Tier 1."""
    from hark.core.policy import classify_shell_command

    return int(classify_shell_command(str(args.get("command") or ""))["tier"])


def v3_shell(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Canonical v3 Windows shell runner backed by hark.tools.shell.win_run (Tier 0/1/2/4)."""
    _ensure_hark_pkg()
    from hark.tools import shell as shell_mod

    core = _core()
    ctx = dict(context or {})
    if core is not None and not ctx.get("project_root"):
        pr = core._project_root()
        if pr is not None:
            ctx["project_root"] = str(pr)
    ctx.setdefault("enforce_tier", False)  # the pipeline gates the tier, not win_run

    cmd = str(args.get("command") or "").strip()
    cwd = str(args.get("cwd") or "").strip() or None
    sh_name = str(args.get("shell") or "powershell").strip()
    try:
        timeout = float(str(args.get("timeout") or shell_mod.DEFAULT_TIMEOUT_S).strip().rstrip("s"))
    except (TypeError, ValueError):
        return {"error": "timeout must be a number of seconds, for example 30."}
    _emit_progress("shell", "shell.run", cmd[:100], pct=25)

    res = shell_mod.win_run(cmd, cwd=cwd, shell=sh_name, timeout=timeout, ctx=ctx)

    # Fail-open Trimtok compression for verbose terminal outputs
    if core is not None and res.get("output"):
        try:
            trinity = core.get_trinity()
            tt = trinity.get("trimtok")
            if tt is not None and tt.enabled and tt.available():
                folded = tt.compress_output(str(res["output"]), kind="terminal")
                if folded.get("compressed"):
                    res["output"] = folded["text"]
                    res["trimtok_compressed"] = True
        except Exception:
            pass

    _emit_progress("shell", "shell.done", cmd[:80], pct=100, status="done" if res.get("ok") else "error")
    return res


_BENIGN_BROWSER_NAV_RE = re.compile(
    r"\b(next|prev|previous|chapter|page|tab|read|more|expand|show|play|pause|skip|watch|listen|"
    r"home|back|forward|article|episode|section|video|track|song|result|menu|toc|contents)\b|"
    r"(ตอนต่อไป|หน้าถัดไป|ตอนก่อนหน้า|อ่านต่อ|เปิดดู|เล่นเพลง|ข้าม|ขยาย|แท็บ)",
    re.IGNORECASE,
)


def _browser_tier(args: dict[str, Any], _ctx: dict[str, Any]) -> int:
    """Tier browser actions: read-only navigation=0, media_tab=1, unlabeled/fill=2, destructive/outbound=3-4."""
    action = str(args.get("action") or "snapshot").strip().lower()
    if action == "media_action":
        action = "media_tab"
    if action in ("open", "read", "scroll", "tabs", "switch_tab", "snapshot", "close"):
        return 0
    if action == "media_tab":
        return 1
    if action == "fill":
        return 2
    if action == "click":
        try:
            from hark.llm.router import SMART_ROUTER
            from hark.tools import browser as web
            from hark.tools.bsk_driver import BSK_DRIVER
            ref = args.get("ref")
            provider = getattr(web.SESSION, "_hark_browser_provider", None)
            label = ""
            url = ""
            if provider != "bsk":
                label = str(web.SESSION.label_for_ref(ref) or "").strip()
            if not label and provider != "playwright":
                label = str(BSK_DRIVER.label_for_ref(ref) or "").strip()
                url = BSK_DRIVER.active_tab_url
            return SMART_ROUTER.classify_browser_click(label, url)
        except Exception:
            return 2
    return 1


_BROWSER_PROVIDER_ATTR = "_hark_browser_provider"
_BROWSER_PROVIDER_LOCK = threading.RLock()
_BSK_ONLY_BROWSER_ACTIONS = frozenset({"tabs", "switch_tab", "media_tab"})


def _use_live_bsk(web_mod: Any) -> Any:
    """Return the live BSK driver only for the real BrowserSession, never patched test sessions."""
    if type(web_mod.SESSION) is not web_mod.BrowserSession:
        return None
    from hark.tools.bsk_driver import BSK_DRIVER
    return BSK_DRIVER if BSK_DRIVER.available() else None


def _serialize_browser_provider(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Keep provider selection and the corresponding browser action in one critical section."""
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with _BROWSER_PROVIDER_LOCK:
            return fn(*args, **kwargs)
    wrapped.__name__ = getattr(fn, "__name__", "browser_action")
    wrapped.__doc__ = getattr(fn, "__doc__", None)
    return wrapped


def _resolve_browser_provider(web_mod: Any, action: str) -> tuple[Any, Optional[dict[str, str]], bool]:
    """Pin one backend to the shared BrowserSession; never migrate refs across providers.

    A provider switch is allowed only on an explicit new open after the pinned BSK
    bridge becomes unavailable, or after closing a Playwright session. BSK-only actions
    cannot silently switch a Playwright session to BSK.
    """
    session = web_mod.SESSION
    if type(session) is not web_mod.BrowserSession:
        return _use_live_bsk(web_mod), None, False

    with _BROWSER_PROVIDER_LOCK:
        pinned = getattr(session, _BROWSER_PROVIDER_ATTR, None)
        if pinned == "playwright":
            if action in _BSK_ONLY_BROWSER_ACTIONS:
                return None, {
                    "error": (
                        f"Browser provider is pinned to Playwright for this session; "
                        f"{action} requires BSK. Close the Playwright session before starting a new BSK session."
                    ),
                    "code": "browser_provider_mismatch",
                }, False
            return None, None, False

        live_bsk = _use_live_bsk(web_mod)
        if pinned == "bsk":
            if live_bsk is not None:
                return live_bsk, None, False
            if action == "open":
                # Drop the old BSK session and refs before establishing a new Playwright context.
                from hark.tools.bsk_driver import BSK_DRIVER
                BSK_DRIVER.invalidate_local_context()
                setattr(session, _BROWSER_PROVIDER_ATTR, "playwright")
                return None, None, True
            return None, {
                "error": (
                    "Browser provider is pinned to BSK, but the live bridge is unavailable. "
                    "No Playwright fallback was attempted; use browser.open explicitly to start a new session."
                ),
                "code": "browser_provider_unavailable",
            }, False

        if action in _BSK_ONLY_BROWSER_ACTIONS and live_bsk is None:
            return None, {
                "error": f"{action} requires the live BSK browser bridge; no browser provider has been selected.",
                "code": "browser_provider_unavailable",
            }, False

        provider = "bsk" if live_bsk is not None else "playwright"
        setattr(session, _BROWSER_PROVIDER_ATTR, provider)
        return live_bsk, None, False


@_serialize_browser_provider
def v3_browser(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Browser actions stay on one provider for the lifetime of the active browser session."""
    _ensure_hark_pkg()
    from hark.tools import browser as web
    from hark.tools.bsk_driver import normalize_http_url

    action = str(args.get("action") or "snapshot").strip().lower()
    if action == "media_action":
        action = "media_tab"
    _emit_progress("browser", f"browser.{action}", str(args.get("url") or args.get("media_action") or args.get("ref") or "")[:80], pct=30)
    normalized_open_url = None
    if action == "open":
        raw = str(args.get("url") or "").strip()
        normalized_open_url, uerr = normalize_http_url(raw)
        if uerr or not normalized_open_url:
            return {"error": (uerr or "open needs an http(s) url.") + " " + _open_instead(raw)}

    if action == "close":
        with _BROWSER_PROVIDER_LOCK:
            pinned = getattr(web.SESSION, _BROWSER_PROVIDER_ATTR, None)
            if pinned == "bsk":
                return {
                    "error": "The live BSK provider does not expose a close operation; the active provider pin was retained.",
                    "code": "browser_provider_close_unsupported",
                }
            try:
                result = web.SESSION.close()
            except Exception as exc:
                return {"error": f"browser close failed: {type(exc).__name__}: {exc}"}
            if hasattr(web.SESSION, _BROWSER_PROVIDER_ATTR):
                delattr(web.SESSION, _BROWSER_PROVIDER_ATTR)
            return result

    bsk, provider_error, provider_reset = _resolve_browser_provider(web, action)
    if provider_error:
        return provider_error

    try:
        if action == "tabs":
            if bsk is None:
                return {"error": "Requires live browser bridge (bsk) to list live browser tabs."}
            res = bsk.tabs()
        elif action == "switch_tab":
            if bsk is None:
                return {"error": "Requires live browser bridge (bsk) to switch live browser tabs."}
            res = bsk.switch_tab(str(args.get("tab") or args.get("url") or args.get("query") or ""))
        elif action == "media_tab":
            if bsk is None:
                return {"error": "Requires live browser bridge (bsk) for same-tab media control."}
            res = bsk.media_tab(
                str(args.get("media_action") or "status"),
                query=str(args.get("query") or ""),
                seek=str(args.get("seek") or ""),
                index=args.get("index"),
                site=str(args.get("site") or "auto"),
            )
        elif action == "open":
            res = bsk.open(normalized_open_url) if bsk is not None else web.SESSION.open(normalized_open_url)
        elif action == "read":
            lim = int(args.get("limit") or 4000)
            res = bsk.read(lim) if bsk is not None else web.SESSION.read(lim)
        elif action == "scroll":
            d = str(args.get("direction") or "down")
            amt = int(args.get("amount") or 600)
            res = bsk.scroll(d, amt) if bsk is not None else web.SESSION.scroll(d, amt)
        elif action == "snapshot":
            lim = int(args.get("limit") or 60)
            res = bsk.snapshot(lim) if bsk is not None else web.SESSION.snapshot(lim)
        elif action == "click":
            if args.get("ref") is None:
                return {"error": "ref is required: the number the last snapshot returned."}
            res = bsk.click(args["ref"]) if bsk is not None else web.SESSION.click(int(args["ref"]))
        elif action == "fill":
            if args.get("ref") is None:
                return {"error": "ref is required: the number the last snapshot returned."}
            res = bsk.fill(args["ref"], str(args.get("text") or "")) if bsk is not None else web.SESSION.fill(int(args["ref"]), str(args.get("text") or ""))
        else:
            return {"error": "browser action must be open, read, scroll, tabs, switch_tab, snapshot, click, fill, media_tab, or close."}
    except Exception as exc:
        if isinstance(exc, (web.BrowserActionRejected, web.BrowserActionOutcomeUnknown)):
            result = exc.as_result()
            result["error"] = f"browser {action} failed: {type(exc).__name__}: {exc}"
            return result
        return {"error": f"browser {action} failed: {type(exc).__name__}: {exc}"}
    if provider_reset:
        res["provider_reset"] = {
            "from": "bsk",
            "to": "playwright",
            "reason": "explicit_open_after_bsk_unavailable",
        }
    _emit_progress("browser", f"browser.{action}", "done", pct=100, status="error" if "error" in res else "done")
    return res


def _open_instead(raw: str) -> str:
    """What to call when browser open is handed something that is not http(s)."""
    text = str(raw or "").strip()
    if not text:
        return "browser open needs url=<http(s) url or bare domain>. To launch an app or a local file use act(action='open', target=<app name or path>)."
    if re.match(r"^(file:|[a-zA-Z]:[\\/]|\\\\|/)", text):
        return ("browser cannot open local paths. Use act(action='open', target=<path>) to open it in its app, "
                "or files(action='read', path=<path>) to read the text here.")
    return ("Pass a full http(s) url or a bare domain (example.com). "
            "To launch a local app or file use act(action='open', target=<app name or path>).")


def _act_tier(args: dict[str, Any], _ctx: dict[str, Any]) -> int:
    """Tier an action by what it can do, not by its name: a blind click and ctrl+enter count."""
    action = str(args.get("action") or "").strip().lower()
    label = str(args.get("name") or args.get("target") or "").strip()
    from hark.core import policy as policy_mod

    if action in ("click", "double_click", "right_click"):
        has_point = isinstance(args.get("x"), (int, float)) and isinstance(args.get("y"), (int, float))
        if not label and has_point:
            return 2  # nobody knows what sits under that point
        return int(policy_mod.classify_desktop_action(action, label)["tier"])
    if action == "hotkey":
        keys = str(args.get("keys") or args.get("target") or "").lower()
        if policy_mod.classify_desktop_action("hotkey", keys)["risky"] or any(
                k in keys for k in ("enter", "return", "f4", "delete")):
            return 3  # submit, close, or delete without naming a control
        return 1
    if action == "drag":
        return 2  # moving a file or a window is a write
    return 1


def v3_act(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Canonical v3 desktop action tool: open, focus, click, double_click, right_click, drag, scroll, type, hotkey, media."""
    _ensure_hark_pkg()
    from hark.tools import desktop as desk_mod

    action = str(args.get("action") or "").strip().lower()
    _emit_progress("act", f"act.{action}", str(args.get("target") or args.get("name") or args.get("keys") or "")[:80], pct=35)

    if action == "open":
        if str(args.get("kind") or "").strip().lower() == "music":
            from hark.tools import browser as web
            bsk = _use_live_bsk(web)
            if bsk is not None:
                res = bsk.media_tab("search_in_tab", query=str(args.get("target") or ""), site=str(args.get("site") or "youtube"))
            else:
                res = desktop_open(args, context)
        else:
            res = desktop_open(args, context)
    elif action == "media":
        res = media_control({"action": args.get("media_action") or args.get("command") or args.get("target") or "",
                             "steps": args.get("steps", 1)}, context)
    elif action == "focus":
        query = str(args.get("target") or args.get("title") or args.get("name") or "").strip()
        if not query:
            return {"error": "focus needs target=<part of the window title>. "
                             "Call screen(action='windows') to list open windows, then pass the title."}
        res = desk_mod.focus_window(query)
    elif action in ("click", "double_click", "right_click"):
        x, y = args.get("x"), args.get("y")
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            btn = "right" if action == "right_click" else "left"
            clicks = 2 if action == "double_click" else 1
            MOUSE_GUARD.resume()  # a move before the request is the user moving on, not an override
            res = desk_mod.desktop_click_point(int(x), int(y), button=btn, clicks=clicks, guard=MOUSE_GUARD)
        else:
            res = desktop_click(args, context)
    elif action == "drag":
        try:
            MOUSE_GUARD.resume()
            res = desk_mod.desktop_drag(
                int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"]),
                guard=MOUSE_GUARD,
            )
        except (KeyError, TypeError, ValueError):
            res = {"error": "drag requires integer x1, y1, x2, y2."}
    elif action == "scroll":
        x = int(args["x"]) if isinstance(args.get("x"), (int, float)) else None
        y = int(args["y"]) if isinstance(args.get("y"), (int, float)) else None
        try:
            amount = int(float(args.get("amount") or 3))
        except (TypeError, ValueError):
            return {"error": "scroll amount must be a number of wheel steps, for example 3."}
        res = desk_mod.desktop_scroll(
            direction=str(args.get("direction") or "down"),
            amount=amount,
            x=x, y=y,
        )
    elif action == "type":
        res = desk_mod.desktop_type(str(args.get("text") or ""))
    elif action == "hotkey":
        res = desk_mod.desktop_hotkey(str(args.get("keys") or args.get("target") or ""))
    else:
        return {"error": "act action must be open, focus, click, double_click, right_click, drag, scroll, type, hotkey, or media."}

    _emit_progress("act", f"act.{action}", "done", pct=100, status="error" if "error" in res else "done")
    return res


def v3_screen(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Canonical v3 sensing tool: window, list_windows, ui, clipboard, time, capture."""
    _ensure_hark_pkg()
    from hark.tools import desktop as desk_mod, vision as vis_mod

    action = str(args.get("action") or "window").strip().lower()
    if action == "window":
        info = vis_mod.get_active_window_info()
        return {"status": "ok", "window": info.get("title") or "(none)", **info}
    if action == "list_windows":
        return {"status": "ok", **desk_mod.list_windows(include_empty=bool(args.get("include_empty", False)))}
    if action == "ui":
        return desktop_context({"what": "ui", "limit": args.get("limit", 40)}, context)
    if action == "clipboard":
        return read_clipboard({}, context)
    if action == "time":
        return desktop_context({"what": "time"}, context)
    if action == "capture":
        core = _core()
        settings = core.load_settings() if core is not None else {}
        mode = str(args.get("mode") or settings.get("vision_crop") or "window")
        return core.capture_screen(mode=mode) if core is not None else {"error": "core unavailable"}
    return {"error": "screen action must be window, list_windows, ui, clipboard, time, or capture."}


def v3_mission(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Canonical v3 autonomous mission tool: start, status, steer, cancel, rollback."""
    core = _core()
    if core is None:
        return {"error": "core unavailable"}
    action = str(args.get("action") or "status").strip().lower()
    mid = str(args.get("mission_id") or "").strip()
    if action == "start":
        goal = str(args.get("goal") or "").strip()
        if not goal:
            return {"error": "goal is required to start a mission."}
        max_steps = max(1, min(int(args.get("max_steps") or 20), 50))
        new_id = core.start_mission(goal, max_steps=max_steps)
        rec = core.MISSION_RUNNER.get_mission(new_id)
        return {"status": "started", "mission_id": new_id, "mission": rec.to_dict() if rec else {"id": new_id}}
    if action == "status":
        if mid:
            rec = core.MISSION_RUNNER.get_mission(mid)
            return rec.to_dict() if rec else {"error": f"Unknown mission '{mid}'."}
        return {"status": "ok", "missions": core.MISSION_RUNNER.list_missions()}
    if action == "steer":
        instruction = str(args.get("instruction") or "").strip()
        if not mid or not instruction:
            return {"error": "mission_id and instruction are required to steer."}
        ok = core.MISSION_RUNNER.steer(mid, instruction)
        return {"status": "steered" if ok else "not_running", "ok": ok, "mission_id": mid}
    if action == "cancel":
        if not mid:
            return {"error": "mission_id is required to cancel."}
        ok = core.MISSION_RUNNER.cancel(mid)
        return {"status": "cancelled" if ok else "not_running", "ok": ok, "mission_id": mid}
    if action == "rollback":
        if not mid:
            return {"error": "mission_id is required to rollback."}
        return core.MISSION_RUNNER.rollback(mid)
    return {"error": "mission action must be start, status, steer, cancel, or rollback."}


def _parse_forge_params(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _step_tool_tier(tool_name: str, step_args: dict[str, Any]) -> int:
    if tool_name == "files":
        act = str(step_args.get("action") or "list").strip().lower()
        if act in ("write", "edit", "create", "append"):
            try:
                from hark.core.policy import classify_file_write_tier
                return max(2, int(classify_file_write_tier(str(step_args.get("path") or ""))))
            except Exception:
                return 2
        if act == "undo":
            return 4
        return 0
    spec = REGISTRY.get(tool_name)
    if spec is None:
        return 4
    if callable(spec.tier):
        try:
            return int(spec.tier(step_args, {}))
        except Exception:
            return 2
    return int(spec.tier or 0)


def _forge_tier(args: dict[str, Any], _ctx: dict[str, Any]) -> int:
    from hark.forge.evolver import compute_routine_max_tier
    from hark.forge.router import resolve_forge_item
    from hark.forge.store import FORGE_STORE

    store = (_ctx or {}).get("forge_store") or FORGE_STORE
    action = str(args.get("action") or "list").strip().lower()
    if action in ("list", "show", "health", "watch_start", "watch_stop"):
        return 0
    params = _parse_forge_params(args.get("params"))
    item_id = str(args.get("id") or params.get("id") or "").strip().lower()
    existing = store.get_item(item_id) if item_id else None
    kind = str(args.get("kind") or params.get("kind") or (existing.get("kind") if isinstance(existing, dict) else "") or "").strip().lower()

    if action in ("prune", "rollback"):
        return 4 if kind == "script" else 2

    if action in ("create", "update", "merge"):
        if kind == "script":
            return 4  # Strictly Tier 4 click-only before script activation/modification
        if action == "merge":
            raw_tids = args.get("target_ids") or params.get("target_ids") or ""
            tids = [s.strip() for s in raw_tids.split(",") if s.strip()] if isinstance(raw_tids, str) else [str(s).strip() for s in (raw_tids or []) if str(s).strip()]
            for sid in tids:
                src = store.get_item(sid)
                if isinstance(src, dict) and src.get("kind") == "script":
                    return 4
        if kind == "adapter":
            new_spec = params.get("spec") if isinstance(params.get("spec"), dict) else {}
            if existing is not None and "url_patterns" in new_spec:
                old_pats = (existing.get("spec") or {}).get("url_patterns")
                if new_spec.get("url_patterns") != old_pats:
                    return 2
            return 0
        if kind == "widget":
            return 0
        if kind == "routine":
            steps = (params.get("spec") or {}).get("steps") if isinstance(params.get("spec"), dict) else []
            if not steps and isinstance(existing, dict):
                steps = (existing.get("spec") or {}).get("steps") or []
            max_t, _ = compute_routine_max_tier(steps if isinstance(steps, list) else [], params.get("smoke_input"), tier_fn=_step_tool_tier)
            return max_t
        return 2

    if action == "run":
        target = str(args.get("id") or args.get("query") or "").strip()
        item = store.get_item(target) or resolve_forge_item(target, store.list_items(), kind=kind or None)
        if item is None:
            return 0
        ikind = str(item.get("kind") or "")
        if ikind in ("widget", "adapter"):
            return 0
        if ikind == "script":
            return 2
        if ikind == "routine":
            steps = (item.get("spec") or {}).get("steps") or []
            max_t, _ = compute_routine_max_tier(steps, params, tier_fn=_step_tool_tier)
            return max_t
    return 2


def v3_forge(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Unified Reusable Forge dispatcher: run, list, show, create, update, merge, prune, rollback, health, watch."""
    from hark.core.policy import secret_block_reason
    from hark.forge.evolver import ForgeEvolver, execute_routine
    from hark.forge.router import resolve_forge_item
    from hark.forge.sandbox import run_sandboxed_script
    from hark.forge.store import FORGE_STORE
    from hark.forge.widgets import render_widget
    from hark.tools.registry import _scan_args_for_secrets

    ctx = context if isinstance(context, dict) else {}
    store = ctx.get("forge_store") or FORGE_STORE
    evolver = ForgeEvolver(store)
    action = str(args.get("action") or "list").strip().lower()
    params = _parse_forge_params(args.get("params"))
    secret_hit = _scan_args_for_secrets(params, secret_block_reason)
    if secret_hit:
        return {"error": str(secret_hit), "code": "secret_blocked"}

    kind = str(args.get("kind") or params.get("kind") or "").strip().lower()
    item_id = str(args.get("id") or params.get("id") or "").strip().lower()

    if action == "list":
        rows = store.list_items(kind=kind or None)
        return {
            "status": "ok",
            "count": len(rows),
            "items": [
                {"id": r["id"], "kind": r["kind"], "name": r["name"], "version": r["version"], "triggers": r.get("triggers", [])[:5]}
                for r in rows
            ],
        }
    if action == "show":
        item = store.get_item(item_id) or resolve_forge_item(str(args.get("query") or item_id), store.list_items())
        if item is None:
            return {"error": f"Forge item '{item_id or args.get('query')}' not found."}
        return {"status": "ok", "item": item, "snapshots": store.list_snapshots(item["id"])}
    if action == "health":
        rows = store.list_items(kind=kind or None)
        return {
            "status": "ok",
            "items": [{"id": r["id"], "kind": r["kind"], "version": r["version"], "health": r.get("health", {})} for r in rows],
            "prune_candidates": store.prune_candidates(),
        }
    if action == "run":
        query = str(args.get("id") or args.get("query") or "").strip()
        item = store.get_item(query) or resolve_forge_item(query, store.list_items(), kind=kind or None)
        if item is None:
            return {"error": f"No Forge item matched '{query}'."}
        t0 = time.monotonic()
        ikind = str(item.get("kind") or "")
        if ikind == "widget":
            rendered = render_widget(item, params or item.get("smoke_input"))
            elapsed = round((time.monotonic() - t0) * 1000.0, 1)
            if not rendered.get("ok"):
                rb = store.record_run(item["id"], ok=False, elapsed_ms=elapsed, error=str(rendered.get("error") or ""))
                if rb.get("rolled_back"):
                    _emit_progress("forge", "rollback", f"Auto-rolled back {item['id']} to v{rb['restored_version']}", status="done")
                return {"error": rendered.get("error") or "Widget render failed."}
            store.record_run(item["id"], ok=True, elapsed_ms=elapsed)
            _emit_progress(
                "forge", "widget", rendered["title"], status="done",
                meta={"widget_id": rendered["widget_id"], "title": rendered["title"], "html": rendered["html"], "data": rendered["data"]},
            )
            # NEVER return raw HTML to Gemini Live (preserves TPM budget and prevents notice leaks)
            return {
                "status": "rendered",
                "widget_id": rendered["widget_id"],
                "title": rendered["title"],
                "summary": rendered["summary"],
            }
        if ikind == "adapter":
            store.record_run(item["id"], ok=True, elapsed_ms=1.0)
            return {"status": "ok", "id": item["id"], "kind": "adapter", "spec": item.get("spec") or {}}
        if ikind == "script":
            src = str((item.get("spec") or {}).get("source") or "")
            out = run_sandboxed_script(src, params or item.get("smoke_input"))
            elapsed = float(out.get("elapsed_ms") or round((time.monotonic() - t0) * 1000.0, 1))
            rb = store.record_run(item["id"], ok=bool(out.get("ok")), elapsed_ms=elapsed, error=str(out.get("error") or ""))
            if rb.get("rolled_back"):
                _emit_progress("forge", "rollback", f"Auto-rolled back {item['id']} to v{rb['restored_version']}", status="done")
                out["auto_rolled_back"] = rb["restored_version"]
            return out
        if ikind == "routine":
            outer_tier = _forge_tier(args, ctx) if ctx.get("approved") else 0
            approval_src = str(ctx.get("approval_source") or "")
            core = _core()
            out = execute_routine(
                item,
                params,
                tool_runner=lambda tn, ta, sc: core.run_server_tool(tn, ta, sc),
                tier_fn=_step_tool_tier,
                outer_approved_tier=outer_tier,
                approval_source=approval_src,
            )
            elapsed = round((time.monotonic() - t0) * 1000.0, 1)
            if out.get("status") != "needs_approval":
                rb = store.record_run(item["id"], ok=bool(out.get("ok")), elapsed_ms=elapsed, error=str(out.get("error") or ""))
                if rb.get("rolled_back"):
                    _emit_progress("forge", "rollback", f"Auto-rolled back {item['id']} to v{rb['restored_version']}", status="done")
                    out["auto_rolled_back"] = rb["restored_version"]
            return out
        return {"error": f"Unsupported Forge kind '{ikind}'."}

    if action in ("create", "update"):
        candidate = dict(params)
        if item_id:
            candidate["id"] = item_id
        if kind:
            candidate["kind"] = kind
        if args.get("instruction") and not candidate.get("spec"):
            return {"error": "Provide structured spec in params (or call via Forge Workshop / Brain synthesis)."}
        return evolver.create_or_update(
            candidate,
            force_new=bool(params.get("force_new")),
            update_existing=(action == "update"),
        )
    if action == "merge":
        raw_tids = args.get("target_ids") or params.get("target_ids") or ""
        if isinstance(raw_tids, str):
            tids = [s.strip() for s in raw_tids.split(",") if s.strip()]
        elif isinstance(raw_tids, list):
            tids = [str(s).strip() for s in raw_tids if str(s).strip()]
        else:
            tids = []
        return evolver.merge_items(item_id, tids)
    if action == "rollback":
        try:
            ver = params.get("version")
            return store.rollback_item(item_id, version=int(ver) if ver is not None else None)
        except Exception as exc:
            return {"error": str(exc)}
    if action == "prune":
        if item_id:
            try:
                return store.delete_item(item_id)
            except Exception as exc:
                return {"error": str(exc)}
        return {"status": "ok", "candidates": store.prune_candidates()}
    if action in ("watch_start", "watch_stop"):
        try:
            from hark.forge.watcher import WATCH_LEARNER
            if action == "watch_start":
                return WATCH_LEARNER.start(
                    name=str(args.get("query") or params.get("name") or item_id or "custom_routine"),
                    trigger=str(params.get("trigger") or args.get("instruction") or ""),
                    store=store,
                )
            return WATCH_LEARNER.stop()
        except Exception as exc:
            return {"error": str(exc)}
    return {"error": f"Unknown forge action '{action}'."}


def _register_builtin_desktop_tools() -> None:
    REGISTRY.register(ToolSpec(
        name="ask_web",
        label="Checked the web",
        setting="google_search",
        default_enabled=True,
        async_reply=True,
        group="web",
        routing_hint="Quick web facts, news, weather, or summarizing a URL.",
        description="Search the web for current facts or summarize a URL.",
        properties={
            "query": {**_S, "description": "Search query or question."},
            "url": {**_S, "description": "Optional URL to read."},
        },
        required=("query",),
        handler=ask_web,
    ))
    REGISTRY.register(ToolSpec(
        name="desktop_open",
        label="Opened on desktop",
        setting="desktop_tools",
        default_enabled=True,
        async_reply=True,
        catalog_visible=False,
        description="Legacy alias for act(action='open').",
        properties={
            "target": {**_S},
            "kind": {**_S, "enum": ["auto", "app", "music", "url", "search"]},
            "site": {**_S, "enum": ["youtube", "spotify", "google", "web"]},
        },
        required=("target",),
        handler=desktop_open,
    ))
    REGISTRY.register(ToolSpec(
        name="media_control",
        label="Controlled media",
        setting="desktop_tools",
        default_enabled=True,
        catalog_visible=False,
        description="Legacy alias for act(action='media').",
        properties={
            "action": {**_S, "enum": sorted(_WIN_MEDIA_KEYS)},
            "steps": {"type": "INTEGER"},
        },
        required=("action",),
        handler=media_control,
    ))
    REGISTRY.register(ToolSpec(
        name="read_aloud",
        label="Reading aloud",
        setting="desktop_tools",
        default_enabled=True,
        async_reply=True,
        group="reader",
        routing_hint="Read a file, novel, URL, or clipboard aloud passage-by-passage (or speak='local' for long chapters).",
        description="Read a file, URL, or clipboard aloud with bookmarks; speak='local' offloads to local TTS.",
        properties={
            "source": {**_S, "description": "File path, URL, or 'clipboard'."},
            "action": {**_S, "enum": ["start", "resume", "next", "previous", "status", "list", "stop"]},
            "mode": {**_S, "enum": ["verbatim", "summary"]},
            "speak": {**_S, "enum": ["voice", "local"]},
            "chars": {"type": "INTEGER"},
        },
        handler=read_aloud,
    ))
    REGISTRY.register(ToolSpec(
        name="desktop_context",
        label="Checked desktop context",
        setting="desktop_tools",
        default_enabled=True,
        catalog_visible=False,
        description="Legacy alias for screen.",
        properties={
            "what": {**_S, "enum": ["all", "window", "clipboard", "ui", "time"]},
            "limit": {"type": "INTEGER"},
        },
        handler=desktop_context,
    ))
    REGISTRY.register(ToolSpec(
        name="local_mcp",
        label="Used local MCP",
        setting="mcp_tools",
        default_enabled=True,
        async_reply=True,
        group="mcp",
        routing_hint="List, call, add, enable or disable MCP servers: stdio or remote HTTP.",
        description="Manage MCP servers in mcp.json: stdio command or remote url, on/off each.",
        properties={
            "action": {**_S, "enum": ["list", "call", "add", "remove", "enable", "disable"]},
            "server": {**_S},
            "name": {**_S},
            "command": {**_S},
            "url": {**_S},
            "auth": {**_S},
            "args": {**_S},
            "env": {**_S},
            "tool": {**_S},
            "arguments": {**_S, "description": "JSON object string."},
        },
        required=("action",),
        tier=_local_mcp_tier,
        handler=local_mcp,
    ))
    REGISTRY.register(ToolSpec(
        name="set_timer",
        label="Desktop timer",
        setting="desktop_tools",
        default_enabled=True,
        group="desktop",
        routing_hint="Set, list, or cancel local countdown reminders.",
        description="Set, list, or cancel a local countdown timer.",
        properties={
            "action": {**_S, "enum": ["set", "list", "cancel"]},
            "minutes": {"type": "INTEGER"},
            "seconds": {"type": "INTEGER"},
            "label": {**_S},
            "timer_id": {**_S},
        },
        handler=set_timer,
    ))
    # ── Canonical v3/Wave-1 tool declarations ───────────────────────────────────────────────────
    REGISTRY.register(ToolSpec(
        name="files",
        label="Worked with files",
        setting="file_tools",
        default_enabled=True,
        group="files",
        routing_hint="List, find, read, grep, edit/write, or undo workspace files.",
        description="Workspace files: list, find, read, grep, write, undo.",
        properties={
            "action": {**_S, "enum": ["list", "find", "read", "grep", "write", "undo"]},
            "path": {**_S},
            "pattern": {**_S},
            "mode": {**_S, "enum": ["edit", "create", "append"]},
            "old": {**_S},
            "new": {**_S},
            "edits": {"type": "ARRAY", "items": {**_S}, "description": "Multi-hunk [{old,new}]."},
            "glob": {**_S, "description": "grep: *.py filter."},
            "offset": {"type": "INTEGER"},
            "limit": {"type": "INTEGER"},
            "depth": {"type": "INTEGER"},
        },
        required=("action",),
        tier=_files_tier,
        verify=_verify_written,
        handler=v3_files,
    ))
    REGISTRY.register(ToolSpec(
        name="shell",
        label="Ran shell command",
        setting="shell_tools",
        default_enabled=True,
        async_reply=True,
        group="system",
        routing_hint="Run read-only checks/tests immediately or mutating shell commands with approval.",
        description="Run a shell command (Tier 0/1 reads/tests auto-run; Tier 2/4 park for approval).",
        properties={
            "command": {**_S},
            "cwd": {**_S},
            "shell": {**_S, "enum": ["powershell", "cmd", "exec"]},
            "timeout": {"type": "INTEGER"},
        },
        required=("command",),
        tier=_shell_tier,
        handler=v3_shell,
    ))
    REGISTRY.register(ToolSpec(
        name="act",
        label="Acted on desktop",
        setting="desktop_tools",
        default_enabled=True,
        async_reply=True,
        group="desktop",
        routing_hint="Open desktop apps/URLs, focus windows, click/type/scroll/hotkey, or OS volume/media keys (use browser media_tab for YouTube/Spotify tabs).",
        description="Desktop actions: open apps/URLs, focus, click (by UI name/id or x/y), drag, scroll, type, hotkey, or OS media/volume.",
        properties={
            "action": {**_S, "enum": ["open", "focus", "click", "double_click", "right_click",
                                      "drag", "scroll", "type", "hotkey", "media"]},
            "target": {**_S},
            "kind": {**_S, "enum": ["auto", "app", "music", "url", "search"]},
            "site": {**_S, "enum": ["youtube", "spotify", "google", "web"]},
            "name": {**_S},
            "id": {**_S},
            "text": {**_S},
            "keys": {**_S},
            "direction": {**_S, "enum": ["up", "down", "left", "right"]},
            "amount": {"type": "INTEGER"},
            "x": {"type": "INTEGER"}, "y": {"type": "INTEGER"},
            "x1": {"type": "INTEGER"}, "y1": {"type": "INTEGER"},
            "x2": {"type": "INTEGER"}, "y2": {"type": "INTEGER"},
        },
        required=("action",),
        tier=_act_tier,
        handler=v3_act,
    ))
    REGISTRY.register(ToolSpec(
        name="browser",
        label="Used the web page",
        setting="browser_tools",
        default_enabled=True,
        async_reply=True,
        group="web",
        routing_hint="Read logged-in web pages (Tier 0), switch tabs, click/fill refs, or control YouTube/Spotify in the same tab (media_tab).",
        description="Live browser & same-tab media control: open, read, scroll, tabs, switch_tab, snapshot, click, fill, media_tab, close. "
                    "Click/fill results distinguish rejected, unknown, command-completed-unverified, and effect-confirmed outcomes. "
                    "Only effect_confirmed proves the page-level effect; inspect with a fresh snapshot after unknown/unverified results and never blindly retry.",
        properties={
            "action": {**_S, "enum": ["open", "read", "scroll", "tabs", "switch_tab", "snapshot", "click", "fill", "media_tab", "close"]},
            "url": {**_S},
            "tab": {**_S},
            "ref": {"type": "INTEGER"},
            "text": {**_S},
            "direction": {**_S, "enum": ["up", "down", "top", "bottom"]},
            "media_action": {**_S, "enum": ["play", "pause", "toggle", "seek", "next", "previous", "status", "list_tracks", "pick_track", "search_in_tab"]},
            "seek": {**_S},
            "query": {**_S},
            "index": {"type": "INTEGER"},
            "site": {**_S, "enum": ["youtube", "spotify", "auto"]},
            "limit": {"type": "INTEGER"},
        },
        required=("action",),
        tier=_browser_tier,
        handler=v3_browser,
    ))
    REGISTRY.register(ToolSpec(
        name="screen",
        label="Inspected screen",
        setting="desktop_tools",
        default_enabled=True,
        group="desktop",
        routing_hint="Check active window, window list, UI tree, clipboard, or time before taking a screenshot.",
        description="Desktop sensing: active window, list_windows, UI tree, clipboard, time, or capture.",
        properties={
            "action": {**_S, "enum": ["window", "list_windows", "ui", "clipboard", "time", "capture"]},
            "mode": {**_S, "enum": ["window", "cursor", "desktop"]},
            "limit": {"type": "INTEGER"},
        },
        required=("action",),
        handler=v3_screen,
    ))
    REGISTRY.register(ToolSpec(
        name="mission",
        label="Managed mission",
        setting="desktop_tools",
        default_enabled=True,
        async_reply=True,
        group="missions",
        routing_hint="Delegate multi-step coding, testing, or research work to background MissionRunner so voice stays free.",
        description="Background multi-step MissionRunner: start, status, steer, cancel, or rollback.",
        properties={
            "action": {**_S, "enum": ["start", "status", "steer", "cancel", "rollback"]},
            "goal": {**_S},
            "mission_id": {**_S},
            "instruction": {**_S},
            "max_steps": {"type": "INTEGER"},
        },
        required=("action",),
        handler=v3_mission,
    ))
    from hark.tools.self_inspect import run_self_inspect, self_inspect_tier
    REGISTRY.register(ToolSpec(
        name="self_inspect",
        label="Checked hark status",
        group="system",
        routing_hint="Inspect hark's live tools, workspace projects, quota, Brain, incidents, latency, or update allowlisted settings (turn_detection, primary_language, screen_look, voice, deep_think_voice, visual_widgets_mode).",
        description="Inspect hark live status/quota/workspace/incidents or configure one allowlisted setting.",
        properties={
            "action": {**_S, "enum": ["status", "configure"]},
            "key": {**_S, "description": "Setting key to update."},
            "value": {**_S, "description": "New value for configure."},
        },
        required=("action",),
        tier=self_inspect_tier,
        handler=run_self_inspect,
    ))
    REGISTRY.register(ToolSpec(
        name="forge",
        label="Used Unified Forge",
        group="forge",
        routing_hint="Run or manage reusable routines, starter visual widgets (diagram/compare_table/chart/step_guide/code_diff/animated_scene), site adapters, sandbox scripts, or Watch & Learn.",
        description="Unified Forge: run/manage reusable routines, visual widgets, adapters, sandbox scripts, or Watch & Learn.",
        properties={
            "action": {**_S, "enum": ["run", "list", "show", "create", "update", "merge", "prune", "rollback", "health", "watch_start", "watch_stop"]},
            "id": {**_S},
            "query": {**_S},
            "kind": {**_S, "enum": ["routine", "script", "adapter", "widget"]},
            "params": {**_S, "description": "JSON object string."},
            "instruction": {**_S},
            "target_ids": {**_S},
        },
        required=("action",),
        tier=_forge_tier,
        handler=v3_forge,
    ))


_register_builtin_desktop_tools()
