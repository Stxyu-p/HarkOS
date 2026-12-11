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

_HARK_ROOT = str(Path(__file__).resolve().parent)
if _HARK_ROOT not in sys.path:
    sys.path.insert(0, _HARK_ROOT)

from hark.tools.registry import ToolPipeline, ToolRegistry as _BaseToolRegistry, ToolSpec  # noqa: E402,F401
from hark_paths import resolve_user_paths


_S = {"type": "STRING"}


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


def _dictate_mutating(args: dict[str, Any], _ctx: dict[str, Any]) -> bool:
    action = str((args or {}).get("action") or "").strip().lower()
    return action in ("dictionary_add", "dictionary_remove")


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
        mutating=_dictate_mutating,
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
        mutating=True,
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
        mutating=True,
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


class ToolRegistry(_BaseToolRegistry):
    """Thread-safe catalog + ToolPipeline registry sharing canonical ToolSpec."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._pipeline_lock = threading.Lock()
        self._pipeline: Any = None

    @property
    def _tools(self) -> dict[str, ToolSpec]:
        return self._specs

    def register(self, spec: ToolSpec) -> ToolSpec:
        with self._lock:
            return super().register(spec)

    def get(self, name: str) -> Optional[ToolSpec]:
        with self._lock:
            return super().get(name)

    def names(self) -> set[str]:
        with self._lock:
            return set(self._specs.keys())

    def catalog(self, settings: dict[str, Any], *, include_hidden: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            specs = list(self._specs.values())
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
            specs = list(self._specs.values())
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

    def pipeline(self) -> ToolPipeline:
        """One ToolPipeline over this registry: enabled check, secret guard, approval gate, progress."""
        with self._pipeline_lock:
            if self._pipeline is None:
                self._pipeline = ToolPipeline(
                    self,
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




def _local_mcp_mutating(args: dict[str, Any], _context: dict[str, Any]) -> bool:
    """MCP calls can perform arbitrary actions; only listing is safe unattended."""
    return str(args.get("action") or "list").strip().lower() != "list"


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




from hark.tools import browser_dispatch as _browser_dispatch_mod  # noqa: E402
from hark.tools import forge_dispatch as _forge_dispatch_mod  # noqa: E402
from hark.tools import ops as _ops_mod  # noqa: E402

_verify_written = _ops_mod._verify_written
_files_mutating = _ops_mod._files_mutating
_heal_into_project = _ops_mod._heal_into_project
_shell_mutating = _ops_mod._shell_mutating
_act_mutating = _ops_mod._act_mutating

_BROWSER_PROVIDER_ATTR = _browser_dispatch_mod._BROWSER_PROVIDER_ATTR
_BROWSER_PROVIDER_LOCK = _browser_dispatch_mod._BROWSER_PROVIDER_LOCK
_BSK_ONLY_BROWSER_ACTIONS = _browser_dispatch_mod._BSK_ONLY_BROWSER_ACTIONS
_browser_mutating = _browser_dispatch_mod._browser_mutating
_use_live_bsk = _browser_dispatch_mod._use_live_bsk
_serialize_browser_provider = _browser_dispatch_mod._serialize_browser_provider
_open_instead = _browser_dispatch_mod._open_instead

_parse_forge_params = _forge_dispatch_mod._parse_forge_params


def v3_files(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_files(args, context, core_resolver=_core, emit_progress_fn=_emit_progress)


def v3_shell(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_shell(args, context, core_resolver=_core, emit_progress_fn=_emit_progress)


def _resolve_browser_provider(web_mod: Any, action: str) -> tuple[Any, Optional[dict[str, str]], bool]:
    return _browser_dispatch_mod._resolve_browser_provider(web_mod, action, use_live_bsk_fn=_use_live_bsk)


def v3_browser(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _browser_dispatch_mod.v3_browser(
        args, _context, emit_progress_fn=_emit_progress, use_live_bsk_fn=_use_live_bsk,
    )


def v3_act(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_act(
        args, context,
        desktop_open_fn=desktop_open, desktop_click_fn=desktop_click,
        media_control_fn=media_control, mouse_guard=MOUSE_GUARD,
        use_live_bsk_fn=_use_live_bsk, emit_progress_fn=_emit_progress,
    )


def v3_screen(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_screen(
        args, context,
        desktop_context_fn=desktop_context, read_clipboard_fn=read_clipboard, core_resolver=_core,
    )


def v3_mission(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_mission(args, _context, core_resolver=_core)


def _step_tool_mutating(tool_name: str, step_args: dict[str, Any]) -> bool:
    return _forge_dispatch_mod._step_tool_mutating(tool_name, step_args, registry=REGISTRY)


def _forge_mutating(args: dict[str, Any], _ctx: dict[str, Any]) -> bool:
    return _forge_dispatch_mod._forge_mutating(args, _ctx, registry=REGISTRY)


def v3_forge(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _forge_dispatch_mod.v3_forge(
        args, context, core_resolver=_core, emit_progress_fn=_emit_progress, registry=REGISTRY,
    )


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
        description="Read file/URL/clip aloud; speak='local' for local TTS.",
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
        description="MCP servers: list, call, add, remove, on/off.",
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
            "arguments": {**_S},
        },
        required=("action",),
        mutating=_local_mcp_mutating,
        handler=local_mcp,
    ))
    REGISTRY.register(ToolSpec(
        name="set_timer",
        label="Desktop timer",
        setting="desktop_tools",
        default_enabled=True,
        group="desktop",
        routing_hint="Set, list, or cancel local countdown reminders.",
        description="Set/list/cancel local timer.",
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
        description="Files: list/find/read/grep/write/undo.",
        properties={
            "action": {**_S, "enum": ["list", "find", "read", "grep", "write", "undo"]},
            "path": {**_S},
            "pattern": {**_S},
            "mode": {**_S, "enum": ["edit", "create", "append"]},
            "old": {**_S},
            "new": {**_S},
            "edits": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"old": {**_S}, "new": {**_S}, "replace_all": {"type": "BOOLEAN"}}}},
            "glob": {**_S},
            "offset": {"type": "INTEGER"},
            "limit": {"type": "INTEGER"},
            "depth": {"type": "INTEGER"},
        },
        required=("action",),
        mutating=_files_mutating,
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
        description="Run shell command (Tier 0-1 auto; 2+ needs approval).",
        properties={
            "command": {**_S},
            "cwd": {**_S},
            "shell": {**_S, "enum": ["powershell", "cmd", "exec"]},
            "timeout": {"type": "INTEGER"},
        },
        required=("command",),
        mutating=_shell_mutating,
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
        description="Desktop: open/focus/click/drag/scroll/type/hotkey/media.",
        properties={
            "action": {**_S, "enum": ["open", "focus", "click", "double_click", "right_click",
                                      "drag", "scroll", "type", "hotkey", "media"]},
            "target": {**_S},
            "kind": {**_S, "enum": ["auto", "app", "music", "url", "search"]},
            "site": {**_S, "enum": ["youtube", "spotify", "google", "web"]},
            "media_action": {**_S, "enum": sorted(_WIN_MEDIA_KEYS)},
            "steps": {"type": "INTEGER"},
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
        mutating=_act_mutating,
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
        description="Live browser & tab media; snapshot before retry if unverified.",
        properties={
            "action": {**_S, "enum": ["open", "read", "scroll", "tabs", "switch_tab", "snapshot", "click", "fill", "media_tab", "close"]},
            "url": {**_S},
            "tab": {**_S},
            "ref": {"type": "INTEGER"},
            "text": {**_S},
            "direction": {**_S, "enum": ["up", "down", "top", "bottom"]},
            "amount": {"type": "INTEGER"},
            "media_action": {**_S, "enum": ["play", "pause", "toggle", "seek", "next", "previous", "status", "list_tracks", "pick_track", "search_in_tab"]},
            "seek": {**_S},
            "query": {**_S},
            "index": {"type": "INTEGER"},
            "site": {**_S, "enum": ["youtube", "spotify", "auto"]},
            "limit": {"type": "INTEGER"},
        },
        required=("action",),
        mutating=_browser_mutating,
        handler=v3_browser,
    ))
    REGISTRY.register(ToolSpec(
        name="screen",
        label="Inspected screen",
        setting="desktop_tools",
        default_enabled=True,
        group="desktop",
        routing_hint="Check active window, window list, UI tree, clipboard, or time before taking a screenshot.",
        description="Screen: window, list_windows, ui, clipboard, time, capture.",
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
    from hark.tools.self_inspect import run_self_inspect, self_inspect_mutating
    REGISTRY.register(ToolSpec(
        name="self_inspect",
        label="Checked hark status",
        group="system",
        routing_hint="Inspect hark's live tools, workspace projects, quota, Brain, incidents, latency, or update allowlisted settings (turn_detection, primary_language, screen_look, voice, deep_think_voice, visual_widgets_mode).",
        description="Check status/quota/incidents or configure safe setting.",
        properties={
            "action": {**_S, "enum": ["status", "configure"]},
            "key": {**_S},
            "value": {**_S},
        },
        required=("action",),
        mutating=self_inspect_mutating,
        handler=run_self_inspect,
    ))
    REGISTRY.register(ToolSpec(
        name="forge",
        label="Used Unified Forge",
        group="forge",
        routing_hint="Run or manage routines, widgets, adapters, sandbox scripts, or Watch & Learn.",
        description="Forge: routines, widgets, adapters, scripts, watch.",
        properties={
            "action": {**_S, "enum": ["run", "list", "show", "create", "update", "merge", "prune", "rollback", "health", "watch_start", "watch_stop"]},
            "id": {**_S},
            "query": {**_S},
            "kind": {**_S, "enum": ["routine", "script", "adapter", "widget"]},
            "params": {**_S},
            "instruction": {**_S},
            "target_ids": {**_S},
        },
        required=("action",),
        mutating=_forge_mutating,
        handler=v3_forge,
    ))


_register_builtin_desktop_tools()
