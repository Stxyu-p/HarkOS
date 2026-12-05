"""hark backend routes, mounted at ``/api/plugins/hark/``.

Shared by the Desktop half (``ctx.rest``) and the web dashboard tab (``fetchJSON``). Every
request runs inside the requesting profile's scope (the dashboard mount binds it), so the key,
settings and memory all resolve per profile. The Gemini key never leaves this process: the client
gets a single-use ephemeral token whose constraints lock the whole voice session.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any, NoReturn, Optional

from fastapi import APIRouter, HTTPException

_CORE_PATH = Path(__file__).resolve().parent.parent / "hark_core.py"
_CORE_NAME = "hermes_hark_core"


def _core():
    module = sys.modules.get(_CORE_NAME)
    if module is not None and getattr(module, "__file__", None) == str(_CORE_PATH):
        return module
    spec = importlib.util.spec_from_file_location(_CORE_NAME, _CORE_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {_CORE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_CORE_NAME] = module
    spec.loader.exec_module(module)
    return module


router = APIRouter()

# A runaway reconnect loop must not mint ephemeral tokens without limit. Generous on purpose:
# a healthy call mints once, and a dropped one retries a handful of times.
SESSION_MINTS_PER_MINUTE = 20
_session_mints: list[float] = []


def _session_slot() -> None:
    now = time.monotonic()
    while _session_mints and now - _session_mints[0] > 60:
        _session_mints.pop(0)
    if len(_session_mints) >= SESSION_MINTS_PER_MINUTE:
        raise HTTPException(status_code=429,
                            detail="Too many call starts in a minute. Wait a moment, then try again.")
    _session_mints.append(now)


def _raise(exc: Exception) -> NoReturn:
    core = _core()
    if isinstance(exc, core.GeminiApiError):
        status = int(getattr(exc, "status", 0) or 0)
        code = status if 400 <= status < 600 else 502
        raise HTTPException(status_code=code, detail=str(exc)) from None
    raise exc


@router.get("/status")
async def get_status() -> dict[str, Any]:
    return await asyncio.to_thread(_core().status)


@router.get("/journal")
async def get_journal() -> dict[str, Any]:
    """What the last call left running or finished, so a new call does not start blank."""
    return {"ok": True, **await asyncio.to_thread(_core().journal_state)}


@router.post("/journal/note")
async def post_journal_note(body: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, **await asyncio.to_thread(_core().journal_note, body or {})}


@router.get("/look")
async def get_look() -> dict[str, Any]:
    """One screenshot, only when screen look is on and the user asked for it."""
    return await asyncio.to_thread(_core().capture_screen)


@router.post("/edit/answer")
async def post_edit_answer(body: dict[str, Any]) -> dict[str, Any]:
    """The user's answer to the one edit waiting on screen: apply it, or drop it."""
    body = body or {}
    return {"ok": True, **await asyncio.to_thread(
        _core().answer_edit, bool(body.get("approve")), str(body.get("id") or ""))}


@router.get("/models")
async def get_models(all: bool = False) -> dict[str, Any]:
    core = _core()
    key, _ = await asyncio.to_thread(core.resolve_api_key)
    if not key:
        return {"ok": False, "models": [], "reason": "No Gemini API key is set."}
    try:
        models = await asyncio.to_thread(core.list_live_models, key, include_all=all)
    except Exception as exc:
        _raise(exc)
    return {"ok": True, "models": models, "default": core.DEFAULT_MODEL}


@router.post("/session")
async def create_session(body: dict[str, Any]) -> dict[str, Any]:
    _session_slot()
    try:
        return {"ok": True, **await asyncio.to_thread(_core().create_session, body or {})}
    except Exception as exc:
        _raise(exc)


def _event_ms(value: Any) -> Optional[int]:
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


@router.post("/log")
async def log_tool_call(body: dict[str, Any]) -> dict[str, Any]:
    """Record events from a real call, so a call can be measured after the fact.

    ``body`` is either one event ``{event, tool, args, status, ms, job, session}`` (the old shape,
    ``name``/``args`` still accepted) or a batch ``{"events": [...]}``, which the engine sends every
    couple of seconds. Everything lands in ``<profile>/hark/events.jsonl``, one JSON object per line.
    """
    core = _core()
    body = body if isinstance(body, dict) else {}
    batch = body.get("events")
    rows = batch if isinstance(batch, list) else [body]
    events = []
    for row in rows[:200]:
        row = row if isinstance(row, dict) else {}
        name = str(row.get("tool") or row.get("name") or "")[:60]
        args = row.get("args") or {}
        events.append({
            "ts": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": str(row.get("event") or ("tool.call" if name else "log"))[:40],
            "tool": name,
            "args": json.dumps(args, ensure_ascii=False, default=str)[:4000] if args else "",
            "status": str(row.get("status") or "")[:40],
            "detail": str(row.get("detail") or "")[:200],
            "ms": _event_ms(row.get("ms")),
            "first_audio_ms": _event_ms(row.get("first_audio_ms")),
            "tool_wait_ms": _event_ms(row.get("tool_wait_ms")),
            "job": str(row.get("job") or "")[:40],
            "session": str(row.get("session") or "")[:80],
        })
    await asyncio.to_thread(_append_events, core, events)
    for event in events[:20]:
        if event["tool"]:
            core.logger.info("%s: tool call %s %s", core.PLUGIN_ID, event["tool"], event["args"][:300])
    return {"ok": True, "count": len(events)}


def _append_events(core, events: list[dict[str, Any]]) -> None:
    if not events:
        return
    try:
        path = Path(core._home()) / "hark" / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps({k: v for k, v in event.items() if v not in ("", None)},
                                        ensure_ascii=False) + "\n")
        core.trim_event_log(path)
    except OSError as exc:
        core.logger.debug("hark: event log unwritable (%s)", exc)


@router.post("/tool")
async def run_tool(body: dict[str, Any]) -> dict[str, Any]:
    name = str((body or {}).get("name") or "")
    args = (body or {}).get("args") or {}
    if not isinstance(args, dict):
        raise HTTPException(status_code=400, detail="args must be an object")
    context = (body or {}).get("context")
    result = await asyncio.to_thread(_core().run_server_tool, name, args,
                                     context if isinstance(context, dict) else None)
    return {"ok": "error" not in result, "result": result}


@router.get("/memory")
async def get_memory() -> dict[str, Any]:
    return await asyncio.to_thread(_core().memory_state)


@router.post("/settings")
async def post_settings(body: dict[str, Any]) -> dict[str, Any]:
    """Change any writable setting from the call screen, through Hermes' own config writer."""
    try:
        settings = await asyncio.to_thread(_core().save_settings, body or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "settings": settings}


@router.post("/persona")
async def post_persona(body: dict[str, Any]) -> dict[str, Any]:
    body = body or {}
    try:
        settings = await asyncio.to_thread(_core().set_persona, body.get("name"), body.get("style"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "settings": settings}


@router.delete("/persona/{name}")
async def remove_persona(name: str) -> dict[str, Any]:
    try:
        settings = await asyncio.to_thread(_core().delete_persona, name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "settings": settings}


@router.get("/thread/{session_id}")
async def read_thread(session_id: str, limit: int = 8) -> dict[str, Any]:
    result = await asyncio.to_thread(_core().read_stored_thread, session_id, limit)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return {"ok": True, **result}
