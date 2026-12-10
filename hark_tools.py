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
from functools import wraps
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
    return sys.modules.get("hark_core")


def _local_tts_voice() -> str:
    """The chosen local TTS voice, or "" for language auto-pick."""
    core = _core()
    if core is None:
        return ""
    voice = str(core.load_settings().get("tts_voice") or "auto").strip()
    return "" if voice in ("", "auto") else voice


def _dictate_remove_term_sync(dict_obj: Any, spoken: str) -> dict[str, Any]:
    """Remove one dictionary term under the dictionary's own lock (mirrors the HTTP route)."""
    key = str(spoken or "").strip()
    with dict_obj._lock:
        data = dict_obj.load()
        pmap = data.get("phonetic_map") or {}
        aliases = data.get("aliases") or {}
        removed = False
        if key in pmap:
            pmap.pop(key, None)
            removed = True
        if key in aliases:
            aliases.pop(key, None)
            removed = True
        if not removed:
            raise KeyError(f"No dictionary entry for '{key}'")
        data["phonetic_map"] = pmap
        data["aliases"] = aliases
        dict_obj.save(data)
        return data


def _dictate_tier(args: dict[str, Any], _ctx: dict[str, Any]) -> int:
    action = str((args or {}).get("action") or "").strip().lower()
    if action in ("dictionary_add", "dictionary_remove"):
        return 2
    return 0


def v3_dictate(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Voice surface for the dictate engine: history search + dictionary teach/list/remove."""
    action = str((args or {}).get("action") or "").strip().lower()
    try:
        eng = _core().get_dictate_engine()
    except Exception as exc:  # engine unavailable: report, don't crash the call
        return {"error": f"dictate engine unavailable: {type(exc).__name__}"}
    if action == "history":
        query = str((args or {}).get("query") or "").strip()
        mode = str((args or {}).get("mode") or "").strip() or None
        try:
            limit = int((args or {}).get("limit") or 10)
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(limit, 50))
        items = eng.search_history(query, mode, limit)
        return {"status": "ok", "items": items, "count": len(items)}
    if action == "dictionary_list":
        data = eng.dictionary.load()
        return {"status": "ok", **data}
    if action == "dictionary_add":
        spoken = str((args or {}).get("spoken") or "").strip()
        canonical = str((args or {}).get("canonical") or "").strip()
        if not spoken or not canonical:
            return {"error": "spoken and canonical are required to teach a dictionary term."}
        eng.dictionary.add_term(spoken, canonical)
        return {"status": "added", "spoken": spoken, "canonical": canonical}
    if action == "dictionary_remove":
        spoken = str((args or {}).get("spoken") or "").strip()
        if not spoken:
            return {"error": "spoken is required to remove a dictionary term."}
        try:
            _dictate_remove_term_sync(eng.dictionary, spoken)
        except KeyError as exc:
            return {"error": str(exc)}
        return {"status": "removed", "spoken": spoken}
    return {"error": f"unknown dictate action '{action}'."}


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
        name="dictate",
        label="Dictate history & dictionary",
        setting="dictate_voice",
        default_enabled=True,
        group="dictate",
        routing_hint="Search past dictations, or teach/show/remove dictionary terms by voice.",
        description="Search dictate history; dictionary_add/list/remove teach spoken-to-canonical terms.",
        properties={
            "action": {**_S, "enum": ["history", "dictionary_add", "dictionary_list", "dictionary_remove"]},
            "query": {**_S},
            "mode": {**_S, "enum": sorted(_core().DICTATE_MODES)},
            "spoken": {**_S},
            "canonical": {**_S},
            "limit": {"type": "INTEGER"},
        },
        required=("action",),
        tier=_dictate_tier,
        handler=v3_dictate,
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


# -- Desktop Action Pack: desktop_open, media_control, read_aloud --
# Implementation lives in hark.tools.desktop_action (pure code motion). Facade
# wrappers forward through live hark_tools globals at call time, so tests that
# monkeypatch _open_browser_url, _launch_app, _resolve_youtube_video_id,
# _send_media_key, or _validate_http_url still reach the real consumers.
from hark.tools import desktop_action as _desktop_action_mod  # noqa: E402

_SEARCH_TEMPLATES = _desktop_action_mod._SEARCH_TEMPLATES


def _validate_http_url(raw: str) -> str:
    return _desktop_action_mod._validate_http_url(raw)


def _open_browser_url(url: str) -> bool:
    return _desktop_action_mod._open_browser_url(url)


def desktop_open(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Universal desktop launcher: open an app, play music, open a URL, or search the web."""
    return _desktop_action_mod.desktop_open(
        args, _context, resolve_app_id_fn=_resolve_app_id, launch_app_fn=_launch_app,
        resolve_youtube_video_id_fn=_resolve_youtube_video_id,
        open_browser_url_fn=_open_browser_url, validate_http_url_fn=_validate_http_url)


_WIN_MEDIA_KEYS = _desktop_action_mod._WIN_MEDIA_KEYS
_KEYEVENTF_KEYUP = _desktop_action_mod._KEYEVENTF_KEYUP


def _send_media_key(action: str, steps: int = 1) -> None:
    return _desktop_action_mod._send_media_key(action, steps)


def media_control(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Send a media playback or volume key to the OS."""
    return _desktop_action_mod.media_control(args, _context, send_media_key_fn=_send_media_key)




# ── Story / Document Aloud Reader (chunked + bookmarked per profile) ────────────────────────────

# ── Reader / web-fetch cluster lives in hark.tools.reader (pure code motion) ──────
# Facade re-exports keep every name tests import through hark_tools working;
# wrappers below forward through the live module globals so monkeypatching
# hark_tools._fetch_url_text / _core (see tests/test_pool.py) still reaches
# the real consumers.
from hark.tools import reader as _reader_mod  # noqa: E402

_READER_LOCK = _reader_mod._READER_LOCK
_READER_STATE = _reader_mod._READER_STATE
_READER_MAX_BYTES = _reader_mod._READER_MAX_BYTES
_READER_DEFAULT_CHARS = _reader_mod._READER_DEFAULT_CHARS
_TextExtractor = _reader_mod._TextExtractor
_strip_html = _reader_mod._strip_html
_split_chunks = _reader_mod._split_chunks
_resolve_public_fetch_target = _reader_mod._resolve_public_fetch_target
_validate_public_fetch_url = _reader_mod._validate_public_fetch_url
_PinnedHTTPConnection = _reader_mod._PinnedHTTPConnection
_PinnedHTTPSConnection = _reader_mod._PinnedHTTPSConnection
_PinnedHTTPHandler = _reader_mod._PinnedHTTPHandler
_PinnedHTTPSHandler = _reader_mod._PinnedHTTPSHandler
_PublicFetchRedirectHandler = _reader_mod._PublicFetchRedirectHandler


def _fetch_url_text(url: str) -> tuple[str, str]:
    return _reader_mod._fetch_url_text(url)


def _load_story_source(source: str, project_root: Optional[Path]) -> tuple[str, str]:
    # core resolver is this module's own _core, resolved at call time so
    # tests patching hark_tools._core keep working.
    return _reader_mod._load_story_source(source, project_root, core_resolver=_core)


def _bookmark_file() -> Optional[Path]:
    return _reader_mod._bookmark_file(core_resolver=_core)


def _load_bookmarks() -> dict[str, Any]:
    return _reader_mod._load_bookmarks(core_resolver=_core)


def _bookmark_match(name: str) -> str:
    return _reader_mod._bookmark_match(name, core_resolver=_core)


def _save_bookmark(source: str, title: str, index: int, total: int, chars: int) -> None:
    return _reader_mod._save_bookmark(source, title, index, total, chars, core_resolver=_core)


def _list_readable_files(project_root: Optional[Path]) -> list[str]:
    return _reader_mod._list_readable_files(project_root)


def _summarise_for_reading(text: str, title: str) -> Optional[str]:
    return _reader_mod._summarise_for_reading(text, title, core_resolver=_core)



# -- Story / Document Aloud Reader --
# Implementation lives in hark.tools.aloud (pure code motion). Facade wrapper
# forwards through live hark_tools globals at call time, so tests that
# monkeypatch _core, _local_tts_voice, read_clipboard, _load_story_source,
# _load_bookmarks, _save_bookmark, _bookmark_match, _list_readable_files, or
# _summarise_for_reading still reach the real consumer. _READER_LOCK /
# _READER_STATE stay the shared instances from hark.tools.reader.
from hark.tools import aloud as _aloud_mod  # noqa: E402


def read_aloud(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Universal reader: read any file, web URL, or clipboard aloud in passages with persistent bookmarks."""
    return _aloud_mod.read_aloud(
        args, context, core_resolver=_core, local_tts_voice_fn=_local_tts_voice,
        read_clipboard_fn=read_clipboard, load_story_source_fn=_load_story_source,
        load_bookmarks_fn=_load_bookmarks, save_bookmark_fn=_save_bookmark,
        bookmark_match_fn=_bookmark_match, list_readable_files_fn=_list_readable_files,
        summarise_for_reading_fn=_summarise_for_reading)




# ── Clipboard, Active Window & Local Desktop Timers ─────────────────────────────────────────────
# Implementation lives in hark.tools.desktop_local (pure code motion). Facade
# wrappers forward through live hark_tools globals at call time, so tests that
# monkeypatch _core, _TIMERS, _TIMER_FILE, _notify_timer, _tts_muted,
# _get_clipboard_text, or _get_active_window_title still reach the real code.
from hark.tools import desktop_local as _desktop_local_mod  # noqa: E402

_SECRET_CLIP_RE = _desktop_local_mod._SECRET_CLIP_RE
_TIMER_LOCK = _desktop_local_mod._TIMER_LOCK
_TIMERS = _desktop_local_mod._TIMERS
_TIMERS_RESTORED = False
_TIMER_FILE = _desktop_local_mod._TIMER_FILE


def _get_clipboard_text() -> str:
    return _desktop_local_mod._get_clipboard_text()


def read_clipboard(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Read plain text currently copied to the user's clipboard (secret-guarded)."""
    return _desktop_local_mod.read_clipboard(args, _context, clipboard_text_fn=_get_clipboard_text)


def _get_active_window_title() -> str:
    return _desktop_local_mod._get_active_window_title()


def active_window(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Return the title of the currently focused desktop window (<5ms, no screenshot)."""
    return _desktop_local_mod.active_window(args, _context, window_title_fn=_get_active_window_title)


def _default_timer_path() -> Path:
    """Keep persisted reminders alongside the active HARK user profile."""
    return _desktop_local_mod._default_timer_path()


def _save_timers_locked() -> None:
    """Persist pending timers so a gateway restart cannot silently swallow them."""
    return _desktop_local_mod._save_timers_locked(timers=_TIMERS, timer_file=_TIMER_FILE)


def _tts_muted() -> bool:
    """A test run must not speak or beep; hark_tts owns the same rule."""
    return _desktop_local_mod._tts_muted(core_resolver=_core)


def _notify_timer(label: str, seconds: float = 0) -> dict[str, Any]:
    """Alert the user a timer fired: speak the label, beep only if speech failed."""
    return _desktop_local_mod._notify_timer(
        label, seconds, core_resolver=_core, tts_muted_fn=_tts_muted,
        local_tts_voice_fn=_local_tts_voice)


def _schedule_locked(tid: str, label: str, ends_at: float, secs: float) -> None:
    return _desktop_local_mod._schedule_locked(
        tid, label, ends_at, secs, timers=_TIMERS, timer_file=_TIMER_FILE,
        core_resolver=_core, notify_fn=_notify_timer, tts_muted_fn=_tts_muted,
        local_tts_voice_fn=_local_tts_voice)


def _restore_timers() -> dict[str, int]:
    """Re-arm timers saved before a restart; announce ones that expired while down."""
    return _desktop_local_mod._restore_timers(
        timers=_TIMERS, timer_file=_TIMER_FILE, core_resolver=_core,
        notify_fn=_notify_timer, tts_muted_fn=_tts_muted,
        local_tts_voice_fn=_local_tts_voice)


def set_timer(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Set, list, or cancel a local desktop countdown reminder (no iPhone required)."""
    return _desktop_local_mod.set_timer(
        args, _context, timers=_TIMERS, timer_file=_TIMER_FILE,
        core_resolver=_core, notify_fn=_notify_timer, tts_muted_fn=_tts_muted,
        local_tts_voice_fn=_local_tts_voice)


# -- Desktop input / UI Automation --
# Implementation lives in hark.tools.desktop_input (pure code motion). Facade
# wrappers forward through live hark_tools globals at call time, so tests that
# monkeypatch _ps_file, _uia, _get_active_window_title, _get_active_ui_tree,
# active_window, read_clipboard, or _SECRET_CLIP_RE still reach the real
# consumers. _UIA_WORKER/_UIA_LOCK live in desktop_input as the single shared
# instances behind _uia() below (one worker per process).
from hark.tools import desktop_input as _desktop_input_mod  # noqa: E402

_UI_TREE_PS = _desktop_input_mod._UI_TREE_PS


def _clean_tree(rows: Any, limit: int) -> list[dict[str, str]]:
    return _desktop_input_mod._clean_tree(rows, limit, secret_clip_re=_SECRET_CLIP_RE)


def _get_active_ui_tree(limit: int = 40) -> dict[str, Any]:
    """Read visible, non-password UI elements of the focused window via Windows UI Automation."""
    return _desktop_input_mod._get_active_ui_tree(
        limit, active_window_title_fn=_get_active_window_title, uia_fn=_uia,
        ps_file_fn=_ps_file, secret_clip_re=_SECRET_CLIP_RE)


def _ps_file(script_body: str, payload: dict[str, Any], timeout: float = 15.0) -> Any:
    return _desktop_input_mod._ps_file(script_body, payload, timeout)


_CLICK_PS = _desktop_input_mod._CLICK_PS
_SCROLL_PS = _desktop_input_mod._SCROLL_PS


def desktop_click(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Click a visible control in the focused window by its accessible name (no screenshot)."""
    return _desktop_input_mod.desktop_click(args, _context, uia_fn=_uia, ps_file_fn=_ps_file)


def desktop_scroll(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Scroll the focused window's content without a screenshot."""
    return _desktop_input_mod.desktop_scroll(args, _context, ps_file_fn=_ps_file)


def desktop_context(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Universal fast desktop sensing (no screenshot): window, clipboard, time, ui tree, or all."""
    return _desktop_input_mod.desktop_context(
        args, _context, active_window_fn=active_window, read_clipboard_fn=read_clipboard,
        get_active_ui_tree_fn=_get_active_ui_tree)




def _emit_progress(kind: str, step: str, detail: str = "", pct: Optional[float] = None,
                   status: str = "working", meta: Optional[dict[str, Any]] = None) -> None:
    core = _core()
    bus = getattr(core, "PROGRESS_BUS", None) if core is not None else None
    if bus is not None:
        try:
            bus.emit(kind, step, detail, pct=pct, status=status, meta=meta)
        except Exception:
            pass


# ── Web search / ask_web cluster lives in hark.tools.web_search (pure code motion) ──
# Facade wrapper forwards through live hark_tools globals at call time, so tests
# monkeypatching _core, _fetch_url_text, _search_snippets, _validate_http_url, or
# _emit_progress still reach the real consumer (see tests/test_pool.py,
# tests/test_v3_agent.py, tests/test_v3_api.py). _emit_progress stays here because
# the v3 tool families below also emit through it.
from hark.tools import web_search as _web_search_mod  # noqa: E402

_plain = _web_search_mod._plain


def _search_snippets(query: str, limit: int = 6) -> list[dict[str, str]]:
    return _web_search_mod._search_snippets(query, limit, reader_max_bytes=_READER_MAX_BYTES)


def ask_web(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Universal web Q&A: search the web via Gemini Grounding OR read and answer about a specific URL."""
    return _web_search_mod.ask_web(
        args, _context, core_resolver=_core, emit_progress_fn=_emit_progress,
        validate_http_url_fn=_validate_http_url, fetch_url_text_fn=_fetch_url_text,
        search_snippets_fn=_search_snippets)




# -- Desktop apps & direct music playback --
# Catalog + resolvers live in hark.tools.desktop_action; re-exported here so
# tests importing them through hark_tools keep working.
_APP_CATALOG = _desktop_action_mod._APP_CATALOG
_APP_ALIASES = _desktop_action_mod._APP_ALIASES


def _resolve_app_id(raw: str) -> Optional[str]:
    return _desktop_action_mod._resolve_app_id(raw)


def _launch_app(app_id: str) -> str:
    return _desktop_action_mod._launch_app(app_id)


_INNERTUBE_SEARCH = _desktop_action_mod._INNERTUBE_SEARCH


def _resolve_youtube_video_id(query: str) -> Optional[str]:
    return _desktop_action_mod._resolve_youtube_video_id(query)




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

def _uia() -> Any:
    """One persistent UI Automation worker per process; None where it cannot run."""
    return _desktop_input_mod._uia()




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
    @wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with _BROWSER_PROVIDER_LOCK:
            return fn(*args, **kwargs)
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
        agent_id = str(args.get("agent_id") or "").strip() or None
        try:
            new_id = core.start_mission(goal, max_steps=max_steps, agent_id=agent_id)
        except ValueError as exc:
            return {"error": str(exc)}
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
            # Voice create (A1): no structured spec, just a spoken instruction.
            # Draft through the brain, then let create_or_update run the same
            # verify-before-activate gate as a hand-written spec. Brain comes
            # from the tool context first (tests/hosts inject it), falling back
            # to the configured client; if neither exists, say so loudly.
            brain = ctx.get("forge_brain")
            if brain is None:
                core = _core()
                brain = core.get_brain_client() if core is not None else None
            if brain is None:
                return {"ok": False, "error": "No brain available for Forge synthesis (set a brain model/key or pass one via context)."}
            return evolver.synthesize_with_brain(
                str(args.get("instruction") or ""),
                kind=kind or "routine",
                brain=brain,
            )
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
        routing_hint="Read file/URL/clipboard aloud with bookmarks (speak='local' for long text).",
        description="Read aloud with bookmarks; speak='local' = local TTS.",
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
        routing_hint="List, call, add, enable/disable MCP servers.",
        description="Manage MCP servers (stdio/remote): list, call, add, remove, on/off each.",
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
        routing_hint="List/find/read/grep/write/undo workspace files.",
        description="Workspace files: list/find/read/grep/write/undo.",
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
        routing_hint="Open apps/URLs, click/type/scroll/hotkey, volume/media (browser media_tab for YouTube/Spotify).",
        description="Desktop: open/focus/click/drag/scroll/type/hotkey/media/volume.",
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
        routing_hint="Read logged-in pages, switch tabs, click/fill refs, or control in-tab media.",
        description="Live browser & same-tab media. Only effect_confirmed proves the click/fill worked; " \
                    "after unknown/unverified, fresh snapshot, never blindly retry.",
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
        routing_hint="Delegate multi-step coding, testing, or research work to background MissionRunner so voice stays free. Pass agent_id to pin a specialist when the user names one; omit it to auto-route.",
        description="Background MissionRunner: start/status/steer/cancel/rollback.",
        properties={
            "action": {**_S, "enum": ["start", "status", "steer", "cancel", "rollback"]},
            "goal": {**_S},
            "agent_id": {**_S, "enum": ["generalist", "researcher", "architect", "implementer", "tester", "security", "reviewer", "verifier"]},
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
        routing_hint="Run or manage routines, widgets, adapters, sandbox scripts, or Watch & Learn.",
        description="Forge: run/manage routines, widgets, adapters, scripts, or Watch & Learn.",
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
