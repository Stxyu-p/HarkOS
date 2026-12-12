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


def _invalid(tool: str, msg: str) -> dict[str, Any]:
    return {"error": msg, "code": "invalid_arg", "tool": tool}


_MEMORY_TYPES = frozenset({"fact", "decision", "preference", "note", "lesson"})
_VALID_DICTATE_ACTIONS = frozenset({"history", "dictionary_add", "dictionary_list", "dictionary_remove"})


def _remember_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    kind = str((args or {}).get("type") or "").strip().lower()
    if kind and kind not in _MEMORY_TYPES:
        return _invalid("remember", f"type must be one of: {', '.join(sorted(_MEMORY_TYPES))}.")
    text = str((args or {}).get("text") or "")
    if len(text) > 8000:
        return _invalid("remember", "text is too long (max 8000 characters).")
    return None


def _dictate_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    action = str((args or {}).get("action") or "").strip().lower()
    if action not in _VALID_DICTATE_ACTIONS:
        return _invalid("dictate", f"dictate action must be one of: {', '.join(sorted(_VALID_DICTATE_ACTIONS))}.")
    if action == "dictionary_add":
        if not str(args.get("spoken") or "").strip():
            return _invalid("dictate", "dictionary_add requires spoken term.")
        if not str(args.get("canonical") or "").strip():
            return _invalid("dictate", "dictionary_add requires canonical term.")
    if action == "dictionary_remove" and not str(args.get("spoken") or "").strip():
        return _invalid("dictate", "dictionary_remove requires spoken term.")
    return None


def _browser_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    action = str((args or {}).get("action") or "").strip().lower()
    if action == "media_action":
        action = "media_tab"
    if action not in _VALID_BROWSER_ACTIONS:
        return _invalid("browser", f"browser action must be one of: {', '.join(sorted(_VALID_BROWSER_ACTIONS))}.")
    if action == "media_tab":
        media = str(args.get("media_action") or "status").strip().lower()
        if media not in _VALID_MEDIA_ACTIONS:
            return _invalid("browser", f"media_action must be one of: {', '.join(sorted(_VALID_MEDIA_ACTIONS))}.")
    if action in ("click", "fill", "press", "select"):
        ref = args.get("ref")
        if ref in (None, ""):
            return _invalid("browser", f"browser {action} requires ref from the latest snapshot.")
        try:
            n = int(ref)
        except (TypeError, ValueError):
            return _invalid("browser", "ref must be the integer ref number from the latest snapshot.")
        if isinstance(ref, bool) or (isinstance(ref, float) and not float(ref).is_integer()):
            return _invalid("browser", "ref must be the integer ref number from the latest snapshot.")
        if n < 0:
            return _invalid("browser", "ref must be >= 0.")
    if action in ("fill", "select") and args.get("text") in (None, ""):
        return _invalid("browser", f"browser {action} requires text.")
    if action == "press":
        key = str(args.get("key") or "").strip()
        if not key:
            return _invalid("browser", "browser press requires key, for example 'Enter' or 'Escape'.")
    if action == "scroll":
        direction = str(args.get("direction") or "down").strip().lower()
        if direction not in ("up", "down", "top", "bottom"):
            return _invalid("browser", "scroll direction must be up, down, top, or bottom.")
        amt = args.get("amount")
        if amt not in (None, ""):
            try:
                n = int(amt)
            except (TypeError, ValueError):
                return _invalid("browser", "amount must be a whole number, for example 600.")
            if n < 0:
                return _invalid("browser", "amount must be >= 0.")
    return None


def _files_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    action = str((args or {}).get("action") or "").strip().lower()
    if action == "edit":
        action = "write"
    valid = {"list", "find", "read", "grep", "write", "undo", "mkdir", "move"}
    if action not in valid:
        return _invalid("files", f"files action must be one of: {', '.join(sorted(valid))} (edit is accepted as write with mode=edit).")
    path = str(args.get("path") or "").strip()
    if action in ("read", "write", "undo", "mkdir", "move") and not path:
        return {"error": f"files action='{action}' requires path.", "code": "missing_arg", "tool": "files"}
    if action == "move" and not str(args.get("dst") or "").strip():
        return {"error": "files action='move' requires path and dst.", "code": "missing_arg", "tool": "files"}
    if action == "write":
        mode = str(args.get("mode") or "edit").strip().lower()
        if mode not in ("edit", "create", "append"):
            return _invalid("files", f"Unsupported mode '{mode}'. Use edit, create, or append.")
        if mode in ("create", "append") and args.get("new") in (None, "") and not args.get("edits"):
            return _invalid("files", f"files write mode='{mode}' requires new content.")
    if action == "grep" and not str(args.get("pattern") or "").strip():
        return _invalid("files", "A search pattern is required.")
    if action == "find" and not str(args.get("pattern") or args.get("glob") or "").strip():
        return _invalid("files", "A search pattern is required (pattern or glob).")
    return None


def _shell_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    cmd = str(args.get("command") or "").strip()
    if not cmd:
        return {"error": "shell requires: command.", "code": "missing_arg", "tool": "shell"}
    t = args.get("timeout")
    if t not in (None, ""):
        try:
            n = float(t)
        except (TypeError, ValueError):
            return _invalid("shell", "timeout must be a number of seconds, for example 30.")
        if n <= 0:
            return _invalid("shell", "timeout must be > 0.")
    return None


def _act_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    action = str((args or {}).get("action") or "").strip().lower()
    valid = {"open", "focus", "click", "double_click", "right_click", "drag", "scroll", "type", "hotkey", "media"}
    if action not in valid:
        return _invalid("act", f"act action must be one of: {', '.join(sorted(valid))}.")
    if action in ("click", "double_click", "right_click"):
        has_label = bool(str(args.get("name") or args.get("target") or "").strip())
        x, y = args.get("x"), args.get("y")
        if not has_label:
            try:
                int(x); int(y)
            except (TypeError, ValueError):
                return _invalid("act", "Give the control's visible name or id, or x and y to click a point.")
    if action == "hotkey" and not str(args.get("keys") or args.get("target") or "").strip():
        return _invalid("act", "Hotkey string is empty.")
    if action == "type" and args.get("text") in (None, ""):
        return _invalid("act", "Text is required.")
    if action == "drag":
        vals = [args.get(k) for k in ("x1", "y1", "x2", "y2")]
        try:
            nums = [int(v) for v in vals]
        except (TypeError, ValueError):
            return _invalid("act", "drag requires x1, y1, x2, y2 numbers.")
        if nums[0] == nums[2] and nums[1] == nums[3]:
            return _invalid("act", "drag start and end point are the same.")
    return None


def _screen_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    action = str((args or {}).get("action") or "").strip().lower()
    valid = {"window", "list_windows", "ui", "clipboard", "time", "capture"}
    if action not in valid:
        return _invalid("screen", f"screen action must be one of: {', '.join(sorted(valid))}.")
    if action == "capture":
        mode = str(args.get("mode") or "window").strip().lower()
        if mode not in ("window", "cursor", "desktop"):
            return _invalid("screen", "mode must be window, cursor, or desktop.")
    return None


def _local_mcp_validate(args: dict[str, Any], _ctx: Any) -> Optional[dict[str, Any]]:
    action = str((args or {}).get("action") or "list").strip().lower()
    valid = {"list", "call", "add", "remove", "enable", "disable"}
    if action not in valid:
        return _invalid("local_mcp", f"local_mcp action must be one of: {', '.join(sorted(valid))}.")
    if action in ("call", "remove", "enable", "disable") and not str(args.get("server") or args.get("name") or "").strip():
        return {"error": f"local_mcp action='{action}' requires server.", "code": "missing_arg", "tool": "local_mcp"}
    if action == "call" and not str(args.get("tool") or "").strip():
        return {"error": "local_mcp action='call' requires tool.", "code": "missing_arg", "tool": "local_mcp"}
    if action == "add" and not str(args.get("name") or args.get("server") or "").strip():
        return {"error": "local_mcp action='add' requires name.", "code": "missing_arg", "tool": "local_mcp"}
    if action == "add" and not str(args.get("command") or "").strip() and not str(args.get("url") or "").strip():
        return {"error": "local_mcp action='add' requires command or url.", "code": "missing_arg", "tool": "local_mcp"}
    return None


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
        validate=_remember_validate,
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
        validate=_dictate_validate,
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


from hark.tools.browser import VALID_BROWSER_ACTIONS as _VALID_BROWSER_ACTIONS  # noqa: E402
_VALID_MEDIA_ACTIONS: frozenset[str] = frozenset({
    "play", "pause", "toggle", "seek", "next", "previous", "status", "list_tracks",
    "pick_track", "search_in_tab", "mute", "unmute", "volume_up", "volume_down",
})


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

_browser_mutating = _browser_dispatch_mod._browser_mutating
_serialize_browser = _browser_dispatch_mod._serialize_browser
_open_instead = _browser_dispatch_mod._open_instead

_parse_forge_params = _forge_dispatch_mod._parse_forge_params


def v3_files(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_files(args, context, core_resolver=_core, emit_progress_fn=_emit_progress)


def v3_shell(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_shell(args, context, core_resolver=_core, emit_progress_fn=_emit_progress)


def v3_browser(args: dict[str, Any], _context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _browser_dispatch_mod.v3_browser(
        args, _context, emit_progress_fn=_emit_progress,
    )


def v3_act(args: dict[str, Any], context: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return _ops_mod.v3_act(
        args, context,
        desktop_open_fn=desktop_open, desktop_click_fn=desktop_click,
        media_control_fn=media_control, mouse_guard=MOUSE_GUARD,
        emit_progress_fn=_emit_progress,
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
        validate=_local_mcp_validate,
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
        routing_hint="List/find/read/grep/write/undo/mkdir/move workspace files.",
        description="Files: list/find/read/grep/write/undo/mkdir/move.",
        properties={
            "action": {**_S, "enum": ["list", "find", "read", "grep", "write", "undo", "mkdir", "move"]},
            "path": {**_S},
            "dst": {**_S},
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
        validate=_files_validate,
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
        validate=_shell_validate,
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
        validate=_act_validate,
        handler=v3_act,
    ))
    REGISTRY.register(ToolSpec(
        name="browser",
        label="Used the web page",
        setting="browser_tools",
        default_enabled=True,
        async_reply=True,
        group="web",
        routing_hint="Read logged-in pages, switch tabs, click/fill/select/press refs, navigate back/forward/reload, or control in-tab media.",
        description="Live browser & tab media; snapshot before retry if unverified.",
        properties={
            "action": {**_S, "enum": sorted(_VALID_BROWSER_ACTIONS)},
            "url": {**_S},
            "tab": {**_S},
            "ref": {"type": "INTEGER"},
            "key": {**_S},
            "text": {**_S},
            "direction": {**_S, "enum": ["up", "down", "top", "bottom"]},
            "amount": {"type": "INTEGER"},
            "media_action": {**_S, "enum": sorted(_VALID_MEDIA_ACTIONS)},
            "seek": {**_S},
            "query": {**_S},
            "index": {"type": "INTEGER"},
            "site": {**_S, "enum": ["youtube", "spotify", "auto"]},
            "limit": {"type": "INTEGER"},
        },
        required=("action",),
        mutating=_browser_mutating,
        validate=_browser_validate,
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
    from hark.tools.self_inspect import run_self_inspect, self_inspect_mutating, self_inspect_validate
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
        validate=self_inspect_validate,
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
