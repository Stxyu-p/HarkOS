"""hark backend routes, mounted at ``/api/plugins/hark/``.

Shared by the Desktop half (``ctx.rest``) and the web dashboard tab (``fetchJSON``). Every
request runs inside the requesting profile's scope (the dashboard mount binds it), so the key,
settings and memory all resolve per profile. The Gemini key never leaves this process: the client
gets a single-use ephemeral token whose constraints lock the whole voice session.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, AsyncIterator, NoReturn, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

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
    """What the last call left running or finished, plus persistent Call Continuity digests."""
    core = _core()
    state = await asyncio.to_thread(core.journal_state)
    digests = await asyncio.to_thread(core.recent_call_digests, 6)
    return {"ok": True, **state, "digests": digests}


@router.post("/journal/note")
async def post_journal_note(body: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, **await asyncio.to_thread(_core().journal_note, body or {})}


@router.get("/look")
async def get_look(mode: Optional[str] = None) -> dict[str, Any]:
    """One screenshot (optional ?mode=window|cursor|desktop), only when screen look is on."""
    if mode is not None:
        return await asyncio.to_thread(_core().capture_screen, 1280, mode)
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


# ── v3 Progress, SSE Stream & Ambient Context ───────────────────────────────────────────────────

def _sse_frame(event_name: str, data: dict[str, Any], event_id: Optional[int] = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"{prefix}event: {event_name}\ndata: {payload}\n\n"


@router.get("/progress")
async def get_progress(since: int = 0, limit: Optional[int] = None) -> dict[str, Any]:
    bus = _core().PROGRESS_BUS
    return {"ok": True, "seq": bus.latest_seq, "events": bus.poll(since, limit=limit)}


@router.get("/ambient")
async def get_ambient() -> dict[str, Any]:
    return {"ok": True, **await asyncio.to_thread(_core().ambient_state)}


@router.get("/stream")
async def stream_events(request: Request, since: int = 0, max_events: int = 0) -> StreamingResponse:
    """Server-Sent Events pushing progress, approval, command, and ambient updates."""
    core = _core()
    bus = core.PROGRESS_BUS
    limit = max(0, int(max_events))

    async def _gen() -> AsyncIterator[str]:
        sent = 0
        sub = bus.subscribe(since=since)
        cmd_bus = getattr(core, "COMMAND_BUS", None)
        cmd_seq = cmd_bus.poll(0)[0] if cmd_bus is not None else 0
        last_ping = time.monotonic()
        try:
            amb = await asyncio.to_thread(core.ambient_state)
            yield _sse_frame("ambient", amb)
            sent += 1
            if limit and sent >= limit:
                return

            pending = [item.to_dict() for item in core.APPROVAL_QUEUE.list_pending()]
            if pending:
                yield _sse_frame("approval", {"pending": pending})
                sent += 1
                if limit and sent >= limit:
                    return

            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await sub.aget(timeout=1.0)
                    kind = str(ev.get("kind") or "progress")
                    ev_name = kind if kind in ("approval", "command", "ambient") else "progress"
                    yield _sse_frame(ev_name, ev, event_id=ev.get("seq"))
                    sent += 1
                    if limit and sent >= limit:
                        return
                except asyncio.TimeoutError:
                    if cmd_bus is not None:
                        new_seq, cmds = cmd_bus.poll(cmd_seq)
                        cmd_seq = new_seq
                        for item in cmds:
                            yield _sse_frame("command", item)
                            sent += 1
                            if limit and sent >= limit:
                                return
                    now = time.monotonic()
                    if now - last_ping >= 15.0:
                        last_ping = now
                        yield ": keepalive\n\n"
        except asyncio.CancelledError:
            return
        finally:
            sub.close()

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── v3 Multi-Item Approval Queue (Tier 4 Click-Only Hard Lock) ──────────────────────────────────

@router.get("/approvals")
async def get_approvals() -> dict[str, Any]:
    items = [item.to_dict() for item in _core().APPROVAL_QUEUE.list_pending()]
    return {"ok": True, "pending": items}


def _answer_approval_sync(core: Any, approval_id: str, approve: bool, source: str) -> dict[str, Any]:
    queue = core.APPROVAL_QUEUE
    item = queue.get(approval_id)
    if item is None:
        raise KeyError(f"Unknown approval id: {approval_id}")
    if item.tier >= 4 and source != "ui_click":
        raise PermissionError("Tier 4 approvals require explicit UI click; voice approval is forbidden.")

    # Check if a running mission is paused on this approval_id
    mission_id = str((item.payload or {}).get("mission_id") or "")
    if mission_id:
        rec = core.MISSION_RUNNER.get_mission(mission_id)
        if rec is not None and (rec.pending_approval or {}).get("approval_id") == approval_id:
            core.MISSION_RUNNER.resume(mission_id, approved=approve, source=source)
            updated = queue.get(approval_id)
            out = updated.to_dict() if updated else item.to_dict()
            core.PROGRESS_BUS.emit("approval", "answered", f"{out['action']}: {out['status']}", status="done", meta=out)
            return {"ok": True, "approval": out, "mission_id": mission_id}

    resolved = queue.answer(approval_id, approve, source=source)
    extra: dict[str, Any] = {}
    if approve and resolved.action == "dev_evolution_patch":
        entry_id = str((resolved.payload or {}).get("entry_id") or "")
        if entry_id:
            evo = core.get_evolution_engine()
            extra["evolution"] = evo.apply_evolution(entry_id, approved_source=source)
    out = resolved.to_dict()
    core.PROGRESS_BUS.emit("approval", "answered", f"{out['action']}: {out['status']}", status="done", meta=out)
    return {"ok": True, "approval": out, **extra}


@router.post("/approvals/answer")
async def post_approvals_answer(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    approval_id = str(body.get("id") or body.get("approval_id") or "").strip()
    if not approval_id:
        raise HTTPException(status_code=400, detail="id is required")
    approve = bool(body.get("approve"))
    # Never default missing source to 'ui_click': Tier 4 MUST explicitly prove UI click origin.
    source = str(body.get("source") or "").strip() or "unknown"
    try:
        return await asyncio.to_thread(_answer_approval_sync, _core(), approval_id, approve, source)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


# ── v3 Autonomous Missions ──────────────────────────────────────────────────────────────────────

@router.get("/missions")
async def get_missions() -> dict[str, Any]:
    return {"ok": True, "missions": _core().MISSION_RUNNER.list_missions()}


@router.post("/missions")
async def post_missions(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    goal = str(body.get("goal") or "").strip()
    if not goal:
        raise HTTPException(status_code=400, detail="goal is required")
    try:
        max_steps = max(1, min(int(body.get("max_steps") or 20), 50))
    except (TypeError, ValueError):
        max_steps = 20
    core = _core()
    mid = await asyncio.to_thread(core.start_mission, goal, max_steps=max_steps)
    rec = core.MISSION_RUNNER.get_mission(mid)
    return {"ok": True, "mission_id": mid, "mission": rec.to_dict() if rec else {"id": mid}}


@router.post("/missions/{mission_id}/steer")
async def post_mission_steer(mission_id: str, body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    instruction = str(body.get("instruction") or "").strip()
    if not instruction:
        raise HTTPException(status_code=400, detail="instruction is required")
    runner = _core().MISSION_RUNNER
    rec = runner.get_mission(mission_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown mission '{mission_id}'")
    steered = runner.steer(mission_id, instruction)
    return {"ok": True, "steered": steered, "mission": rec.to_dict()}


@router.post("/missions/{mission_id}/cancel")
async def post_mission_cancel(mission_id: str) -> dict[str, Any]:
    runner = _core().MISSION_RUNNER
    rec = runner.get_mission(mission_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Unknown mission '{mission_id}'")
    cancelled = runner.cancel(mission_id)
    return {"ok": True, "cancelled": cancelled, "mission": rec.to_dict()}


@router.post("/missions/{mission_id}/rollback")
async def post_mission_rollback(mission_id: str) -> dict[str, Any]:
    runner = _core().MISSION_RUNNER
    if runner.get_mission(mission_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown mission '{mission_id}'")
    res = await asyncio.to_thread(runner.rollback, mission_id)
    return {"ok": bool(res.get("ok")), **res}


# ── v3 Brain, Trinity, MCP & Evolution ──────────────────────────────────────────────────────────

@router.post("/brain/test")
async def post_brain_test(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    core = _core()
    try:
        client = await asyncio.to_thread(core.get_brain_client, None, body)
        res = await asyncio.to_thread(client.test_connection)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return res


@router.get("/trinity")
async def get_trinity() -> dict[str, Any]:
    return {"ok": True, **await asyncio.to_thread(_core().trinity_info)}


@router.get("/mcp")
async def get_mcp(inspect: str = "") -> dict[str, Any]:
    core = _core()
    mcp_mod = core._mcp()
    home = core._home()
    if inspect.strip():
        res = await asyncio.to_thread(mcp_mod.list_server_tools, inspect.strip(), home_dir=home)
        if "error" in res:
            raise HTTPException(status_code=404, detail=res["error"])
        return {"ok": True, **res}
    servers = await asyncio.to_thread(mcp_mod.load_mcp_servers, home_dir=home)
    items = [{"name": name, **cfg} for name, cfg in sorted(servers.items())]
    return {
        "ok": True,
        "servers": items,
        "names": sorted(servers.keys()),
        "config": str(mcp_mod.mcp_config_path(home)),
    }


@router.post("/mcp")
async def post_mcp(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    core = _core()
    mcp_mod = core._mcp()
    res = await asyncio.to_thread(
        mcp_mod.add_mcp_server,
        str(body.get("name") or ""),
        str(body.get("command") or ""),
        body.get("args"),
        body.get("env") if isinstance(body.get("env"), dict) else {},
        home_dir=core._home(),
    )
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return {"ok": True, **res}


@router.delete("/mcp/{name}")
async def delete_mcp(name: str) -> dict[str, Any]:
    core = _core()
    mcp_mod = core._mcp()
    res = await asyncio.to_thread(mcp_mod.remove_mcp_server, name, home_dir=core._home())
    if "error" in res:
        raise HTTPException(status_code=404, detail=res["error"])
    return {"ok": True, **res}


@router.get("/evolution")
async def get_evolution() -> dict[str, Any]:
    evo = _core().get_evolution_engine()
    return {
        "ok": True,
        "incidents": await asyncio.to_thread(evo.list_incidents, 50),
        "ledger": await asyncio.to_thread(evo.ledger_entries, 100),
        "dictionary": await asyncio.to_thread(evo.load_dictionary),
    }


@router.post("/evolution/rollback/{entry_id}")
async def post_evolution_rollback(entry_id: str) -> dict[str, Any]:
    evo = _core().get_evolution_engine()
    res = await asyncio.to_thread(evo.rollback_evolution, entry_id)
    if not res.get("ok"):
        code = 404 if "Unknown evolution entry" in str(res.get("error") or "") else 400
        raise HTTPException(status_code=code, detail=res.get("error") or "Rollback failed")
    return res


# ── v3 Dictate (OpenWhispr-Plus) Endpoints ──────────────────────────────────────────────────────

@router.get("/dictate/status")
async def get_dictate_status() -> dict[str, Any]:
    core = _core()
    eng = core.get_dictate_engine()
    dct = await asyncio.to_thread(eng.dictionary.load)
    history = await asyncio.to_thread(eng.search_history, "", None, 200)
    return {
        "ok": True,
        "recording": eng.recorder.is_recording,
        "mode": core._DICTATE_MODE,
        "modes": sorted(core.DICTATE_MODES),
        "hotkeys": {"dictate": "alt+shift+d", "translate": "alt+shift+t"},
        "history_count": len(history),
        "dictionary_count": len(dct.get("phonetic_map") or {}),
    }


def _toggle_dictate_sync(core: Any, mode: str, auto_paste: bool) -> dict[str, Any]:
    eng = core.get_dictate_engine()
    if mode not in core.DICTATE_MODES:
        raise ValueError(f"Unsupported dictate mode '{mode}'. Valid: {sorted(core.DICTATE_MODES)}")
    core._DICTATE_MODE = mode
    if not eng.recorder.is_recording:
        try:
            eng.recorder.start()
        except Exception as exc:
            return {"ok": False, "recording": False, "mode": mode, "error": str(exc)}
        core.PROGRESS_BUS.emit("dictate", "recording", f"Dictate started ({mode})", status="working")
        return {"ok": True, "recording": True, "mode": mode}

    wav_path: Optional[Path] = None
    try:
        wav_path, dur_ms = eng.recorder.stop()
        active_win = ""
        try:
            active_win = core._tools().active_window({}).get("title", "")
        except Exception:
            pass
        entry = eng.dictate_from_wav(
            wav_path, mode=mode, active_window=active_win, auto_paste=auto_paste, duration_ms=dur_ms
        )
        core.PROGRESS_BUS.emit("dictate", "done", entry.get("final_text", "")[:120], pct=100, status="done")
        return {"ok": True, "recording": False, "mode": mode, "entry": entry, "text": entry.get("final_text", "")}
    except Exception as exc:
        core.PROGRESS_BUS.emit("dictate", "error", str(exc)[:120], status="error")
        return {"ok": False, "recording": False, "mode": mode, "error": str(exc)}
    finally:
        if wav_path is not None:
            try:
                wav_path.unlink(missing_ok=True)
            except OSError:
                pass


@router.post("/dictate/toggle")
async def post_dictate_toggle(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    core = _core()
    mode = str(body.get("mode") or core._DICTATE_MODE or "smart").strip().lower()
    auto_paste = bool(body.get("auto_paste", False))
    try:
        return await asyncio.to_thread(_toggle_dictate_sync, core, mode, auto_paste)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _transcribe_dictate_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    eng = core.get_dictate_engine()
    mode = str(body.get("mode") or "smart").strip().lower()
    if mode not in core.DICTATE_MODES:
        raise ValueError(f"Unsupported dictate mode '{mode}'. Valid: {sorted(core.DICTATE_MODES)}")
    active_win = str(body.get("active_window") or "").strip()
    auto_paste = bool(body.get("auto_paste", False))
    raw_text = body.get("text")
    audio_b64 = str(body.get("audio_b64") or "").strip()

    if raw_text is not None and str(raw_text).strip():
        entry = eng.process_text(str(raw_text), mode=mode, active_window=active_win, auto_paste=auto_paste)
        return {"ok": True, "entry": entry, "text": entry["final_text"]}
    if not audio_b64:
        raise ValueError("audio_b64 or text is required")

    try:
        raw_bytes = base64.b64decode(audio_b64, validate=True)
    except Exception:
        raise ValueError("audio_b64 is not valid base64") from None

    fd, tmp_name = tempfile.mkstemp(prefix="hark_upload_", suffix=".wav")
    os.close(fd)
    wav_path = Path(tmp_name)
    try:
        wav_path.write_bytes(raw_bytes)
        entry = eng.dictate_from_wav(wav_path, mode=mode, active_window=active_win, auto_paste=auto_paste)
        return {"ok": True, "entry": entry, "text": entry["final_text"]}
    finally:
        wav_path.unlink(missing_ok=True)


@router.post("/dictate/transcribe")
async def post_dictate_transcribe(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    try:
        return await asyncio.to_thread(_transcribe_dictate_sync, _core(), body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.get("/dictate/history")
async def get_dictate_history(q: str = "", mode: str = "", limit: int = 50) -> dict[str, Any]:
    eng = _core().get_dictate_engine()
    items = await asyncio.to_thread(eng.search_history, q, mode or None, max(1, min(int(limit), 200)))
    return {"ok": True, "items": items}


@router.get("/dictate/dictionary")
async def get_dictate_dictionary() -> dict[str, Any]:
    eng = _core().get_dictate_engine()
    data = await asyncio.to_thread(eng.dictionary.load)
    return {"ok": True, **data}


@router.post("/dictate/dictionary")
async def post_dictate_dictionary(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    spoken = str(body.get("spoken") or "").strip()
    canonical = str(body.get("canonical") or "").strip()
    if not spoken or not canonical:
        raise HTTPException(status_code=400, detail="spoken and canonical are required")
    eng = _core().get_dictate_engine()
    data = await asyncio.to_thread(eng.dictionary.add_term, spoken, canonical)
    return {"ok": True, "dictionary": data}


def _delete_dictate_term_sync(eng: Any, spoken: str) -> dict[str, Any]:
    key = str(spoken or "").strip()
    with eng.dictionary._lock:
        data = eng.dictionary.load()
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
        eng.dictionary.save(data)
        return data


@router.delete("/dictate/dictionary/{spoken}")
async def delete_dictate_dictionary(spoken: str) -> dict[str, Any]:
    eng = _core().get_dictate_engine()
    try:
        data = await asyncio.to_thread(_delete_dictate_term_sync, eng, spoken)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"ok": True, "removed": spoken, "dictionary": data}
