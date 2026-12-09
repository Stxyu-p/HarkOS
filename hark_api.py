"""hark backend routes, mounted at ``/api/plugins/hark/``.

Shared by the Desktop half (``ctx.rest``) and the web dashboard tab (``fetchJSON``). Every
request runs inside the requesting profile's scope (the dashboard mount binds it), so the key,
settings and memory all resolve per profile. The Gemini key never leaves this process: the client
gets a single-use ephemeral token whose constraints lock the whole voice session.
"""

from __future__ import annotations

import asyncio
import ipaddress
import base64
import datetime as _dt
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable, NoReturn, Optional
import io
import xml.etree.ElementTree as ET
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

_PLUGIN_ROOT = Path(__file__).resolve().parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from hark_credentials import (
    CredentialStoreUnavailable,
    credential_store_status,
    delete_gemini_live_api_key,
    set_gemini_live_api_key,
)

_CORE_PATH = Path(__file__).resolve().parent / "hark_core.py"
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


def _require_ui_session(request: Request, core: Any = None) -> str:
    """Return the verified browser UI session or reject the request."""
    core = core or _core()
    session_id = str(request.cookies.get("hark_ui_session") or "").strip()
    ui_token = str(request.headers.get("X-Hark-UI-Token") or "").strip()
    if not core.UI_SESSIONS.verify(session_id, ui_token):
        raise HTTPException(status_code=403, detail="A verified HARK UI session is required.")
    return session_id


def _require_ui_click(request: Request, core: Any = None) -> str:
    if str(request.headers.get("X-Hark-UI-Action") or "").strip().lower() != "click":
        raise HTTPException(status_code=403, detail="An explicit UI click is required.")
    return _require_ui_session(request, core)


def _require_loopback_credential_write(request: Request) -> None:
    """Secret writes are accepted only from a local browser on the same machine."""
    client_host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(client_host)
        mapped = getattr(address, "ipv4_mapped", None)
        is_loopback = address.is_loopback or bool(mapped and mapped.is_loopback)
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise HTTPException(status_code=403, detail="Credential changes are only allowed from this device.")

    origin = request.headers.get("origin", "")
    if origin:
        from urllib.parse import urlsplit
        origin_host = (urlsplit(origin).hostname or "").lower()
        if origin_host not in {"localhost", "127.0.0.1", "::1"}:
            raise HTTPException(status_code=403, detail="Credential changes require a localhost origin.")


@router.get("/setup/status")
async def get_setup_status() -> dict[str, Any]:
    """Return setup readiness and credential-store capability without exposing any secret."""
    core = _core()
    key, source = await asyncio.to_thread(core.resolve_api_key)
    standalone = bool(core._host().is_standalone())
    store = await asyncio.to_thread(credential_store_status) if standalone else {
        "available": False,
        "backend": "Hermes Secret Scope",
        "reason": "Credentials are managed by the active Hermes profile.",
    }
    return {
        "ok": True,
        "host_mode": "standalone" if standalone else "hermes",
        "configured": bool(key),
        "key_source": source or "",
        "credential_store": store,
    }


@router.post("/setup/credentials")
async def post_setup_credentials(body: dict[str, Any], request: Request) -> dict[str, Any]:
    """Store a Gemini Live key in the OS credential manager; never echo or persist it in config."""
    _require_loopback_credential_write(request)
    core = _core()
    if not core._host().is_standalone():
        raise HTTPException(status_code=409, detail="Use the active Hermes profile's secret settings.")
    payload = body if isinstance(body, dict) else {}
    value = payload.get("api_key")
    try:
        await asyncio.to_thread(set_gemini_live_api_key, value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except CredentialStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    key, source = await asyncio.to_thread(core.resolve_api_key)
    return {
        "ok": True,
        "stored": True,
        "configured": bool(key),
        "key_source": source or "",
        "credential_store": await asyncio.to_thread(credential_store_status),
    }


@router.delete("/setup/credentials")
async def delete_setup_credentials(request: Request) -> dict[str, Any]:
    """Remove only the HARK-managed OS credential; environment and key-pool sources are untouched."""
    _require_loopback_credential_write(request)
    core = _core()
    if not core._host().is_standalone():
        raise HTTPException(status_code=409, detail="Use the active Hermes profile's secret settings.")
    try:
        removed = await asyncio.to_thread(delete_gemini_live_api_key)
    except CredentialStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    key, source = await asyncio.to_thread(core.resolve_api_key)
    return {"ok": True, "removed": bool(removed), "configured": bool(key), "key_source": source or ""}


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


@router.post("/edit/proof")
async def post_edit_proof(body: dict[str, Any], request: Request) -> dict[str, Any]:
    """Issue a single-use proof bound to the parked edit and verified UI session."""
    core = _core()
    session_id = _require_ui_click(request, core)
    payload = body if isinstance(body, dict) else {}
    try:
        issued = await asyncio.to_thread(
            core.issue_edit_proof, str(payload.get("id") or ""), session_id=session_id,
            approve=bool(payload.get("approve", True)),
        )
        return {"ok": True, "approval_proof": issued["proof"], "expires_at": issued["expires_at"]}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/edit/answer")
async def post_edit_answer(body: dict[str, Any], request: Request) -> dict[str, Any]:
    """Apply or deny the parked edit; Tier 2 keeps voice approval, click-only edits require proof."""
    core = _core()
    payload = body if isinstance(body, dict) else {}
    approve = bool(payload.get("approve"))
    edit_id = str(payload.get("id") or "")
    source = str(payload.get("source") or "").strip().lower()
    click_only = await asyncio.to_thread(core.edit_requires_click, edit_id)
    if click_only and source != "ui_click":
        raise HTTPException(status_code=403, detail="This file edit requires an explicit UI click.")
    if source == "ui_click":
        session_id = _require_ui_session(request, core)
        try:
            await asyncio.to_thread(
                core.verify_edit_proof, edit_id, payload.get("approval_proof"),
                session_id=session_id, approve=approve,
            )
        except (PermissionError, KeyError, ValueError) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None
    elif source != "voice":
        raise HTTPException(status_code=403, detail="File edit decision must come from voice or a verified UI click.")
    return {"ok": True, **await asyncio.to_thread(core.answer_edit, approve, edit_id)}


@router.get("/models/registry")
async def get_models_registry() -> dict[str, Any]:
    """Return the Model Registry catalog, subsystem bindings, and today's usage counters."""
    core = _core()
    from hark.llm.models import MODEL_REGISTRY
    keys = await asyncio.to_thread(core._pool().load_pool_keys)
    pool_size = max(1, len(keys))
    snap = await asyncio.to_thread(MODEL_REGISTRY.snapshot, pool_size=pool_size)
    return {"ok": True, **snap}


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


_EVENT_SECRET_RE = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}"
    r"|Bearer\s+[A-Za-z0-9._\-]{12,}|BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY)",
    re.I,
)


def _event_code(code: Any, detail: Any, status: str) -> str:
    """A closed-set failure code. Caller text is classified and dropped, never stored."""
    explicit = str(code or "").strip()
    if explicit:
        return re.sub(r"[^a-z_]", "", explicit.lower())[:40]
    if status != "error":
        return ""
    from hark.core import policy as policy_mod

    return policy_mod.error_code(str(detail or ""))


def _privacy_activity_files(core):
    home = Path(core._home())
    continuity_path = Path(core._memory()._continuity_store_path())
    return [("events.jsonl", home / "hark" / "events.jsonl"), ("sessions.jsonl", continuity_path)]

@router.get("/privacy/data")
async def get_privacy_data() -> dict[str, Any]:
    from hark_privacy import activity_manifest, sanitize_event_log
    files = _privacy_activity_files(_core())
    try:
        await asyncio.to_thread(sanitize_event_log, files[0][1])
    except OSError:
        raise HTTPException(status_code=503, detail="Could not safely sanitize the legacy activity log.") from None
    manifest = await asyncio.to_thread(activity_manifest, files)
    return {"ok": True, "files": manifest, "notice": "MemCore journal copies and Hermes conversation history are managed separately."}

@router.get("/privacy/export")
async def get_privacy_export() -> StreamingResponse:
    from hark_privacy import export_activity, sanitize_event_log
    files = _privacy_activity_files(_core())
    try:
        await asyncio.to_thread(sanitize_event_log, files[0][1])
    except OSError:
        raise HTTPException(status_code=503, detail="Could not safely sanitize the legacy activity log.") from None
    try:
        payload = await asyncio.to_thread(export_activity, files)
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from None
    return StreamingResponse(io.BytesIO(payload), media_type="application/zip", headers={"Content-Disposition": "attachment; filename=hark-activity-export.zip"})

@router.delete("/privacy/activity")
async def delete_privacy_activity() -> dict[str, Any]:
    from hark_privacy import delete_activity
    deleted, bytes_removed = await asyncio.to_thread(delete_activity, _privacy_activity_files(_core()))
    return {"ok": True, "deleted": deleted, "bytes_removed": bytes_removed, "notice": "MemCore journal copies and Hermes conversation history are not deleted."}

@router.post("/log")
async def log_tool_call(body: dict[str, Any]) -> dict[str, Any]:
    """Record events from a real call, so a call can be measured after the fact.

    ``body`` is one event or a batch ``{"events": [...]}``. Free text never lands in the log;
    a failure is kept as a closed-set ``code`` so a broken tool stays diagnosable.
    """
    core = _core()
    body = body if isinstance(body, dict) else {}
    batch = body.get("events")
    rows = batch if isinstance(batch, list) else [body]
    events = []
    for row in rows[:200]:
        row = row if isinstance(row, dict) else {}
        name = str(row.get("tool") or row.get("name") or "")[:60]
        status = str(row.get("status") or "")[:40]
        events.append({
            "ts": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": str(row.get("event") or ("tool.call" if name else "log"))[:40],
            "tool": name,
            "status": status,
            "code": _event_code(row.get("code"), row.get("detail"), status),
            "ms": _event_ms(row.get("ms")),
            "first_audio_ms": _event_ms(row.get("first_audio_ms")),
            "tool_wait_ms": _event_ms(row.get("tool_wait_ms")),
            "job": str(row.get("job") or "")[:40],
            "session": str(row.get("session") or "")[:80],
        })
    await asyncio.to_thread(_append_events, core, events)
    for event in events[:20]:
        if event["tool"]:
            core.logger.info("%s: tool call %s", core.PLUGIN_ID, event["tool"])
    return {"ok": True, "count": len(events)}


def _append_events(core, events: list[dict[str, Any]]) -> None:
    if not events:
        return
    try:
        from hark_privacy import sanitize_event_log

        path = Path(core._home()) / "hark" / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            return
        sanitize_event_log(path)
        with path.open("a", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps({k: v for k, v in event.items() if v not in ("", None)},
                                        ensure_ascii=False) + "\n")
        try:
            path.chmod(0o600)
        except OSError:
            pass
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


@router.get("/memory/inventory")
async def get_memory_inventory() -> dict[str, Any]:
    """Read-only ownership/capability inventory; never reads memory contents."""
    return await asyncio.to_thread(_core().memory_inventory)


@router.post("/settings")
async def post_settings(body: dict[str, Any]) -> dict[str, Any]:
    """Change any writable setting from the call screen, through Hermes' own config writer."""
    patch = body or {}
    try:
        settings = await asyncio.to_thread(_core().save_settings, patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if any(k == "hotkeys_enabled" or k.startswith("hotkey_") for k in patch):
        await asyncio.to_thread(_apply_live_hotkeys, _core(), settings)
    return {"ok": True, "settings": settings}


@router.get("/settings/export")
async def get_settings_export() -> dict[str, Any]:
    """Export JSON-safe settings with secret keys strictly stripped."""
    return {"ok": True, "settings": await asyncio.to_thread(_core().export_settings)}


@router.post("/settings/import")
async def post_settings_import(body: dict[str, Any]) -> dict[str, Any]:
    """Import a validated subset of settings, ignoring unknown and secret keys."""
    body = body if isinstance(body, dict) else {}
    payload = body.get("settings")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="settings object is required")
    core = _core()
    try:
        settings = await asyncio.to_thread(core.import_settings, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await asyncio.to_thread(_apply_live_hotkeys, core, settings)
    st = await asyncio.to_thread(core.status)
    return {"ok": True, "settings": settings, "status": st}


@router.post("/persona")
async def post_persona(body: dict[str, Any]) -> dict[str, Any]:
    body = body or {}
    try:
        settings = await asyncio.to_thread(
            _core().set_persona,
            body.get("name"),
            body.get("style"),
            label=str(body.get("label") or ""),
            self_name=str(body.get("self_name") or ""),
        )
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
    core = _core()
    amb = await asyncio.to_thread(core.ambient_state)
    last_dictated = ""
    try:
        hist = await asyncio.to_thread(core.get_dictate_engine().search_history, "", None, 1)
        if hist and isinstance(hist[0], dict):
            last_dictated = str(hist[0].get("final_text") or "")[:300]
    except Exception:
        pass
    return {"ok": True, **amb, "last_dictated_text": last_dictated}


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


def _result_preview(res: Any) -> str:
    if isinstance(res, dict):
        if res.get("error"):
            return f"error: {str(res['error'])[:140]}"
        # A failed tool run without an "error" key (e.g. shell exit code != 0
        # returns ok=False + returncode) must not preview as a bland "done".
        if res.get("ok") is False:
            rc = res.get("returncode")
            detail = str(res.get("stderr") or res.get("output") or res.get("stdout") or "").strip()[:110]
            label = f"exit {rc}" if rc is not None else "failed"
            return f"{label} {detail}".strip()[:140]
        status = str(res.get("status") or ("ok" if res.get("ok") else "")).strip()
        detail = str(res.get("path") or res.get("text") or res.get("message") or res.get("result") or "")[:120]
        return f"{status} {detail}".strip() or "done"
    return str(res or "done")[:140]


def _answer_approval_sync(
    core: Any,
    approval_id: str,
    approve: bool,
    source: str,
    *,
    scope_grant: bool = False,
    proof: Optional[str] = None,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    queue = core.APPROVAL_QUEUE
    item = queue.get(approval_id)
    if item is None:
        raise KeyError(f"Unknown approval id: {approval_id}")
    if item.tier >= 4 and source != "ui_click":
        raise PermissionError("Tier 4 approvals require explicit UI click; voice approval is forbidden.")
    if (item.tier >= 4 or scope_grant) and (not proof or not session_id):
        raise PermissionError("A server-verifiable UI click proof is required for this approval.")
    if scope_grant and (item.tier >= 4 or source != "ui_click" or not approve):
        raise PermissionError("Scope grants require an approved Tier 2–3 action and a verified UI click.")

    scope_granted_key = ""
    payload = item.payload if isinstance(item.payload, dict) else {}
    scopes = getattr(core, "APPROVAL_SCOPES", None)
    if scope_grant and scopes is None:
        raise PermissionError("Approval scope store is unavailable; the approval was not applied.")
    scope_key = ""
    if scope_grant:
        raw_scope = payload.get("scope_key") if "scope_key" in payload else f"{item.action}:tier{item.tier}"
        scope_key = str(raw_scope or "").strip()
        if not scope_key:
            raise PermissionError("Scope approval grant is unavailable when target scope is unknown.")
    mission_id = str(payload.get("mission_id") or "")
    resolved = None
    if mission_id:
        rec = core.MISSION_RUNNER.get_mission(mission_id)
        if rec is not None and (rec.pending_approval or {}).get("approval_id") == approval_id:
            resumed = core.MISSION_RUNNER.resume(
                mission_id, approved=approve, source=source, proof=proof, session_id=session_id
            )
            if not resumed:
                raise ValueError("Mission is no longer waiting on this approval.")
            resolved = queue.get(approval_id)
            if resolved is None or resolved.status not in ("approved", "rejected"):
                raise ValueError("Mission approval did not resolve the pending queue item.")
    if resolved is None:
        resolved = queue.answer(
            approval_id, approve, source=source, proof=proof, session_id=session_id
        )

    if approve and scope_grant:
        scopes = getattr(core, "APPROVAL_SCOPES", None)
        if scopes is not None:
            scope_granted_key = scopes.grant(
                scope_key, tier=item.tier, source=source, approval_receipt=resolved.approval_receipt
            )

    if mission_id and resolved is not None:
        out = resolved.to_dict()
        meta = {
            **out, "approved": bool(approve), "tool": str(payload.get("tool") or out.get("action") or ""),
            "scope_granted": scope_granted_key, "mission_id": mission_id,
        }
        core.PROGRESS_BUS.emit("approval", "resolved", f"{out['action']}: {out['status']}", status="done", meta=meta)
        return {"ok": True, "approval": out, "mission_id": mission_id, "scope_granted": scope_granted_key}

    extra: dict[str, Any] = {}
    resumed_result = getattr(resolved, "callback_result", None)
    if approve and resolved.action == "dev_evolution_patch":
        entry_id = str(payload.get("entry_id") or "")
        if entry_id:
            evo = core.get_evolution_engine()
            extra["evolution"] = evo.apply_evolution(entry_id, approved_source=source)
    elif approve and resumed_result is None and payload.get("tool"):
        resumed_result = core.run_server_tool(
            str(payload["tool"]),
            dict(payload.get("args") or {}),
            {"approved": True, "approval_source": source},
        )
    if resumed_result is not None:
        extra["resumed_result"] = resumed_result
    out = resolved.to_dict()
    meta = {
        **out,
        "approved": bool(approve),
        "tool": str(payload.get("tool") or out.get("action") or ""),
        "scope_granted": scope_granted_key,
        "result_preview": _result_preview(resumed_result) if resumed_result is not None else out["status"],
    }
    core.PROGRESS_BUS.emit("approval", "resolved", f"{out['action']}: {meta['result_preview']}", status="done", meta=meta)
    return {"ok": True, "approval": out, "scope_granted": scope_granted_key, **extra}


@router.post("/approvals/{approval_id}/proof")
async def post_approval_proof(approval_id: str, request: Request, body: dict[str, Any] | None = None) -> dict[str, Any]:
    core = _core()
    session_id = _require_ui_click(request, core)
    payload = body if isinstance(body, dict) else {}
    try:
        issued = await asyncio.to_thread(
            core.APPROVAL_QUEUE.issue_proof, approval_id, session_id=session_id,
            approve=bool(payload.get("approve", True)),
        )
        return {"ok": True, "approval_proof": issued["proof"], "expires_at": issued["expires_at"]}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/approvals/answer")
async def post_approvals_answer(body: dict[str, Any], request: Request) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    approval_id = str(body.get("id") or body.get("approval_id") or "").strip()
    if not approval_id:
        raise HTTPException(status_code=400, detail="id is required")
    approve = bool(body.get("approve"))
    scope_grant = bool(body.get("scope_grant"))
    # Never default missing source to 'ui_click': Tier 4 and scope_grant MUST explicitly prove UI click origin.
    source = str(body.get("source") or "").strip() or "unknown"
    proof = str(body.get("approval_proof") or "").strip() or None
    session_id = None
    if proof or scope_grant or source == "ui_click":
        session_id = _require_ui_session(request, _core())
    try:
        return await asyncio.to_thread(
            _answer_approval_sync, _core(), approval_id, approve, source,
            scope_grant=scope_grant, proof=proof, session_id=session_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/approvals/scopes/clear")
async def post_approvals_scopes_clear() -> dict[str, Any]:
    scopes = getattr(_core(), "APPROVAL_SCOPES", None)
    cleared = int(scopes.clear()) if scopes is not None else 0
    return {"ok": True, "cleared": cleared}


@router.get("/telemetry")
async def get_telemetry(limit: int = 200) -> dict[str, Any]:
    from hark.core.telemetry import latency_summary
    return {"ok": True, "summary": await asyncio.to_thread(latency_summary, limit)}


@router.post("/telemetry")
async def post_telemetry(body: dict[str, Any]) -> dict[str, Any]:
    from hark.core.telemetry import record_metric
    body = body if isinstance(body, dict) else {}
    kind = str(body.get("kind") or "").strip()
    if not kind:
        raise HTTPException(status_code=400, detail="kind is required")
    try:
        ms = float(body.get("ms"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="ms must be a number")
    row = await asyncio.to_thread(record_metric, kind, ms, meta=body.get("meta") if isinstance(body.get("meta"), dict) else None)
    return {"ok": True, "metric": row}


# ── v3 Autonomous Missions ──────────────────────────────────────────────────────────────────────

@router.get("/agents")
async def get_agents() -> dict[str, Any]:
    """Discover available specialist profiles and their public tool scopes."""
    return {"ok": True, "agents": _core().list_agents()}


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
    requested_agent = str(body.get("agent_id") or "").strip() or None
    try:
        mission_kwargs = {"max_steps": max_steps}
        # Preserve compatibility with existing core adapters/callbacks when no
        # specialist was explicitly requested. Older integrations may expose
        # start_mission(goal, max_steps=...) without an agent_id parameter.
        if requested_agent is not None:
            mission_kwargs["agent_id"] = requested_agent
        mid = await asyncio.to_thread(core.start_mission, goal, **mission_kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    rec = core.MISSION_RUNNER.get_mission(mid)
    return {
        "ok": True,
        "mission_id": mid,
        "agent_id": rec.agent_id if rec else "",
        "mission": rec.to_dict() if rec else {"id": mid},
    }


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
    return {"ok": True, "cancelled": cancelled, "cancel_requested": cancelled, "mission": rec.to_dict()}


@router.post("/missions/{mission_id}/rollback")
async def post_mission_rollback(mission_id: str) -> dict[str, Any]:
    runner = _core().MISSION_RUNNER
    if runner.get_mission(mission_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown mission '{mission_id}'")
    res = await asyncio.to_thread(runner.rollback, mission_id)
    if not res.get("ok") and "still running" in str(res.get("error") or "").lower():
        raise HTTPException(status_code=409, detail=res["error"])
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
        url=str(body.get("url") or ""),
        auth=str(body.get("auth") or ""),
    )
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return {"ok": True, **res}


@router.post("/mcp/{name}/enable")
async def post_mcp_enable(name: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Turn one MCP server on or off without deleting its configuration."""
    core = _core()
    payload = body if isinstance(body, dict) else {}
    enabled = bool(payload.get("enabled", True))
    res = await asyncio.to_thread(core._mcp().set_mcp_enabled, name, enabled, home_dir=core._home())
    if "error" in res:
        raise HTTPException(status_code=404, detail=res["error"])
    return {"ok": True, **res}


@router.post("/mcp/{name}/authorize")
async def post_mcp_authorize(name: str) -> dict[str, Any]:
    """Start the OAuth flow for one remote server; poll /mcp/{name}/auth for the outcome."""
    core = _core()
    servers = await asyncio.to_thread(core._mcp().load_mcp_servers, core._home())
    cfg = servers.get(name) or {}
    url = str(cfg.get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail=f"'{name}' is not a remote MCP server.")
    import hark_mcp_oauth

    res = await asyncio.to_thread(hark_mcp_oauth.start_authorization, name, url, home_dir=core._home())
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return {"ok": True, **res}


@router.get("/mcp/{name}/auth")
async def get_mcp_auth(name: str) -> dict[str, Any]:
    core = _core()
    import hark_mcp_oauth

    return {"ok": True, **await asyncio.to_thread(hark_mcp_oauth.authorization_status, name, home_dir=core._home())}


@router.post("/mcp/{name}/revoke")
async def post_mcp_revoke(name: str) -> dict[str, Any]:
    core = _core()
    import hark_mcp_oauth

    return {"ok": True, **await asyncio.to_thread(hark_mcp_oauth.revoke, name, home_dir=core._home())}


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

def _dictate_hud():
    try:
        from hark.dictate_hud import DICTATE_HUD
        return DICTATE_HUD
    except Exception:
        return None


_DICTATE_LOCK = threading.Lock()
_LIVE_DICTATE_SESSION: Any = None


def _try_start_live_dictate(core: Any, eng: Any, resolved: str, hud: Any, hotkey_label: str) -> Optional[Any]:
    """Start live streaming STT or Live Translate when running on Windows with websockets + WinMicRecorder."""
    if os.name != "nt" or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    try:
        from hark.agent.dictate import WinMicRecorder
        if not isinstance(eng.recorder, WinMicRecorder):
            return None
        from hark.agent.dictate_live import LiveTranscribeSession
        from hark.llm.models import MODEL_REGISTRY
        import websockets  # noqa: F401
    except Exception:
        return None
    pool_mod = core._pool()
    keys = pool_mod.load_pool_keys()
    if not keys:
        return None
    is_translate = resolved == "translate_en"
    subsystem = "dictate_translate" if is_translate else "dictate_live"
    live_ladder = MODEL_REGISTRY.ladder_for(subsystem) or (
        ("gemini-4-live-translate", "gemini-3.5-live-translate-preview")
        if is_translate else ("gemini-3.5-transcribe-live",)
    )
    model_id = live_ladder[0]
    last_emit = [0.0]
    last_level_emit = [0.0]

    def _on_update(confirmed: str, interim: str, level: float) -> None:
        if hud is not None:
            hud.update_partial(interim, confirmed_text=confirmed, level=level)
        now = time.monotonic()
        if (now - last_level_emit[0]) >= 0.066:
            last_level_emit[0] = now
            core.PROGRESS_BUS.emit("dictate", "level", "", status="working", meta={"rms": round(float(level or 0.0), 3)})
        preview = " ".join(p for p in (confirmed, interim) if p).strip()
        if preview and (now - last_emit[0]) >= 0.25:
            last_emit[0] = now
            core.PROGRESS_BUS.emit("dictate", "partial", preview[:160], status="working")

    def _on_model_change(active_model: str) -> None:
        if hud is not None and hasattr(hud, "set_model"):
            hud.set_model(active_model)

    sess = LiveTranscribeSession(
        api_keys=keys,
        models=live_ladder,
        mode=resolved,
        target_language="en",
        pool=pool_mod.POOL,
        on_update=_on_update,
        on_model_change=_on_model_change,
    )
    sess.start()
    if hud is not None:
        hud.show_recording(resolved, hotkey=hotkey_label, model=model_id)
    core.PROGRESS_BUS.emit("dictate", "recording", f"Dictate live started ({resolved})", status="working")
    return sess


@router.get("/dictate/status")
async def get_dictate_status() -> dict[str, Any]:
    core = _core()
    eng = core.get_dictate_engine()
    settings = await asyncio.to_thread(core.load_settings)
    dct = await asyncio.to_thread(eng.dictionary.load)
    history = await asyncio.to_thread(eng.search_history, "", None, 200)
    hud = _dictate_hud()
    hud_snap = hud.snapshot() if hud is not None else {}
    hud_phase = str(hud_snap.get("phase") or "")
    is_rec = eng.recorder.is_recording or bool(_LIVE_DICTATE_SESSION is not None and _LIVE_DICTATE_SESSION.is_recording)
    phase = "recording" if is_rec else (hud_phase if hud_phase in ("transcribing", "done", "error") else "idle")
    return {
        "ok": True,
        "recording": is_rec,
        "phase": phase,
        "live_text": " ".join(p for p in (str(hud_snap.get("text") or ""), str(hud_snap.get("partial_text") or "")) if p).strip() if is_rec else "",
        "mode": core._DICTATE_MODE,
        "default_mode": str(settings.get("dictate_default_mode") or "smart"),
        "app_mode": str(settings.get("app_mode") or "assistant"),
        "modes": sorted(core.DICTATE_MODES),
        "hotkeys": {
            "dictate": str(settings.get("hotkey_dictate") or "alt+shift+d"),
            "translate": str(settings.get("hotkey_translate") or "alt+shift+t"),
        },
        "last_entry": history[0] if history else None,
        "history_count": len(history),
        "dictionary_count": len(dct.get("phonetic_map") or {}),
    }


def _toggle_dictate_sync(core: Any, mode: Optional[str], auto_paste: bool) -> dict[str, Any]:
    global _LIVE_DICTATE_SESSION
    with _DICTATE_LOCK:
        eng = core.get_dictate_engine()
        settings = core.load_settings()
        hud = _dictate_hud()
        resolved = str(mode or core._DICTATE_MODE or settings.get("dictate_default_mode") or "smart").strip().lower()
        if resolved not in core.DICTATE_MODES:
            raise ValueError(f"Unsupported dictate mode '{resolved}'. Valid: {sorted(core.DICTATE_MODES)}")
        hotkey_label = str(
            (settings.get("hotkey_translate") or "Alt+Shift+T")
            if resolved == "translate_en"
            else (settings.get("hotkey_dictate") or "Alt+Shift+D")
        )
        core._DICTATE_MODE = resolved

        if _LIVE_DICTATE_SESSION is None and not eng.recorder.is_recording:
            try:
                live_sess = _try_start_live_dictate(core, eng, resolved, hud, hotkey_label)
                if live_sess is not None:
                    _LIVE_DICTATE_SESSION = live_sess
                    return {"ok": True, "recording": True, "phase": "recording", "mode": resolved, "live": True}
            except Exception:
                _LIVE_DICTATE_SESSION = None
            try:
                eng.recorder.start()
            except Exception as exc:
                if hud is not None:
                    hud.show_error(str(exc), mode=resolved)
                core.PROGRESS_BUS.emit("dictate", "error", str(exc), status="error", meta={"mode": resolved})
                return {"ok": False, "recording": False, "mode": resolved, "error": str(exc)}
            if hud is not None:
                hud.show_recording(resolved, hotkey=hotkey_label)
            core.PROGRESS_BUS.emit("dictate", "recording", f"Dictate started ({resolved})", status="working")
            return {"ok": True, "recording": True, "phase": "recording", "mode": resolved}

        wav_path: Optional[Path] = None
        live_sess = _LIVE_DICTATE_SESSION
        _LIVE_DICTATE_SESSION = None
        try:
            active_win = ""
            try:
                active_win = core._tools().active_window({}).get("title", "")
            except Exception:
                pass

            if live_sess is not None:
                live_res = live_sess.stop()
                dur_ms = int(live_res.get("duration_ms") or 0)
                if hud is not None:
                    hud.show_transcribing(resolved, duration_ms=dur_ms)
                core.PROGRESS_BUS.emit("dictate", "transcribing", f"Finalizing ({resolved})…", pct=65, status="working")
                live_text = str(live_res.get("text") or "").strip()
                used_subsystem = "dictate_translate" if live_res.get("translated") else "dictate_live"
                used_model = str(live_res.get("model") or "gemini-3.5-transcribe-live")
                if live_text:
                    try:
                        from hark.llm.models import MODEL_REGISTRY
                        MODEL_REGISTRY.record_usage(used_model, subsystem=used_subsystem, ok=True)
                    except Exception:
                        pass
                    entry = eng.process_text(
                        live_text,
                        mode=resolved,
                        active_window=active_win,
                        auto_paste=auto_paste,
                        duration_ms=dur_ms,
                        already_translated=bool(live_res.get("translated")),
                        source_text=str(live_res.get("source_text") or ""),
                        restore_clipboard=bool(core.load_settings().get("dictate_restore_clipboard", True)),
                    )
                elif live_res.get("pcm_bytes"):
                    try:
                        from hark.llm.models import MODEL_REGISTRY
                        MODEL_REGISTRY.record_usage(used_model, subsystem=used_subsystem, ok=False)
                    except Exception:
                        pass
                    from hark.agent.dictate_live import pcm_to_wav_bytes
                    fd, raw = tempfile.mkstemp(prefix="hark_dictate_fb_", suffix=".wav")
                    os.close(fd)
                    wav_path = Path(raw)
                    wav_path.write_bytes(pcm_to_wav_bytes(live_res["pcm_bytes"]))
                    entry = eng.dictate_from_wav(
                        wav_path, mode=resolved, active_window=active_win, auto_paste=auto_paste, duration_ms=dur_ms
                    )
                else:
                    raise RuntimeError("No audio captured from microphone")
            else:
                wav_path, dur_ms = eng.recorder.stop()
                if hud is not None:
                    hud.show_transcribing(resolved, duration_ms=dur_ms)
                core.PROGRESS_BUS.emit("dictate", "transcribing", f"Transcribing ({resolved})…", pct=55, status="working")
                entry = eng.dictate_from_wav(
                    wav_path, mode=resolved, active_window=active_win, auto_paste=auto_paste, duration_ms=dur_ms
                )

            final_text = str(entry.get("final_text") or "")
            if hud is not None:
                hud.show_result(
                    final_text,
                    mode=resolved,
                    target_window=active_win,
                    pasted=bool(entry.get("pasted")),
                )
            core.PROGRESS_BUS.emit("dictate", "done", final_text[:120], pct=100, status="done")
            try:
                from hark.core.telemetry import record_metric
                if dur_ms > 0:
                    record_metric("dictate_ms", float(dur_ms), meta={"mode": resolved})
            except Exception:
                pass
            return {"ok": True, "recording": False, "phase": "done", "mode": resolved, "entry": entry, "text": final_text}
        except Exception as exc:
            if hud is not None:
                hud.show_error(str(exc), mode=resolved)
            core.PROGRESS_BUS.emit("dictate", "error", str(exc)[:120], status="error")
            return {"ok": False, "recording": False, "phase": "error", "mode": resolved, "error": str(exc)}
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
    raw_mode = body.get("mode")
    mode = str(raw_mode).strip().lower() if raw_mode is not None and str(raw_mode).strip() else None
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
        entry = eng.process_text(str(raw_text), mode=mode, active_window=active_win, auto_paste=auto_paste,
                                 restore_clipboard=bool(core.load_settings().get("dictate_restore_clipboard", True)))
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


# ── Wave 3A: Live Global Hotkeys, Orb Drop, Point & Ask, Floating Overlay ─────────────────────────

_HOTKEY_SETTING_MAP: dict[str, str] = {
    "toggle_call": "hotkey_call",
    "toggle_mute": "hotkey_mute",
    "toggle_dictate": "hotkey_dictate",
    "toggle_translate": "hotkey_translate",
    "toggle_orb": "hotkey_orb",
    "point_ask": "hotkey_point_ask",
}
_SETTING_TO_CMD: dict[str, str] = {v: k for k, v in _HOTKEY_SETTING_MAP.items()}
_HOTKEY_REBIND_HOOK: Optional[Callable[[bool, dict[str, str]], dict[str, Any]]] = None
_HOTKEY_STATUS_HOOK: Optional[Callable[[], dict[str, Any]]] = None
_MAX_DROP_BYTES = 8 * 1024 * 1024
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})


def register_hotkey_hooks(
    *,
    rebind_fn: Optional[Callable[[bool, dict[str, str]], dict[str, Any]]] = None,
    status_fn: Optional[Callable[[], dict[str, Any]]] = None,
) -> None:
    """Attach live hotkey rebind/status callbacks from the standalone server."""
    global _HOTKEY_REBIND_HOOK, _HOTKEY_STATUS_HOOK
    _HOTKEY_REBIND_HOOK = rebind_fn
    _HOTKEY_STATUS_HOOK = status_fn
    try:
        core = _core()
        core._HOTKEY_HOOKS = {"rebind": rebind_fn, "status": status_fn}
    except Exception:
        pass


def _get_hotkey_hooks(core: Any) -> tuple[Optional[Callable], Optional[Callable]]:
    shared = getattr(core, "_HOTKEY_HOOKS", None) or {}
    rebind_fn = _HOTKEY_REBIND_HOOK or shared.get("rebind")
    status_fn = _HOTKEY_STATUS_HOOK or shared.get("status")
    return rebind_fn, status_fn


def _bindings_from_settings(settings: dict[str, Any]) -> dict[str, str]:
    return {cmd: str(settings.get(skey) or "").strip() for cmd, skey in _HOTKEY_SETTING_MAP.items()}


def _load_hotkey_parser() -> Callable[[str], tuple[int, int]]:
    hk_path = Path(__file__).resolve().parent / "hark_hotkey.py"
    mod = sys.modules.get("hark_hotkey")
    if mod is None or getattr(mod, "__file__", None) != str(hk_path):
        spec = importlib.util.spec_from_file_location("hark_hotkey", hk_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {hk_path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hark_hotkey"] = mod
        spec.loader.exec_module(mod)
    return mod.parse_hotkey


def _validate_bindings_offline(bindings: dict[str, str]) -> dict[str, str]:
    parse_fn = _load_hotkey_parser()
    failed: dict[str, str] = {}
    for cmd, spec in bindings.items():
        if not spec:
            continue
        try:
            parse_fn(spec)
        except ValueError as exc:
            failed[cmd] = str(exc)
    return failed


def _apply_live_hotkeys(core: Any, settings: dict[str, Any]) -> dict[str, Any]:
    enabled = bool(settings.get("hotkeys_enabled", True))
    bindings = _bindings_from_settings(settings)
    rebind_fn, _ = _get_hotkey_hooks(core)
    if rebind_fn is not None:
        res = rebind_fn(enabled, bindings) or {}
        return {
            "enabled": enabled,
            "bindings": bindings,
            "registered": dict(res.get("registered") or {}),
            "failed": dict(res.get("failed") or {}),
        }
    failed = _validate_bindings_offline(bindings) if enabled else {}
    return {"enabled": enabled, "bindings": bindings, "registered": {}, "failed": failed}


def _hotkeys_status_sync(core: Any) -> dict[str, Any]:
    settings = core.load_settings()
    enabled = bool(settings.get("hotkeys_enabled", True))
    bindings = _bindings_from_settings(settings)
    _, status_fn = _get_hotkey_hooks(core)
    if status_fn is not None:
        live = status_fn() or {}
        return {
            "ok": True,
            "enabled": enabled,
            "bindings": bindings,
            "registered": dict(live.get("registered") or {}),
            "failed": dict(live.get("failed") or {}),
        }
    return {
        "ok": True,
        "enabled": enabled,
        "bindings": bindings,
        "registered": {},
        "failed": _validate_bindings_offline(bindings) if enabled else {},
    }


@router.get("/hotkeys")
async def get_hotkeys() -> dict[str, Any]:
    """Return configured global hotkeys and live Active vs Conflict status."""
    return await asyncio.to_thread(_hotkeys_status_sync, _core())


def _post_hotkeys_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    if "enabled" in body:
        patch["hotkeys_enabled"] = bool(body["enabled"])
    raw_bindings = body.get("bindings")
    if raw_bindings is not None:
        if not isinstance(raw_bindings, dict):
            raise ValueError("bindings must be an object")
        for key, val in raw_bindings.items():
            cmd = _SETTING_TO_CMD.get(str(key), str(key))
            if cmd not in _HOTKEY_SETTING_MAP:
                raise ValueError(f"Unknown hotkey command '{key}'")
            patch[_HOTKEY_SETTING_MAP[cmd]] = str(val or "").strip().lower()
    settings = core.save_settings(patch) if patch else core.load_settings()
    live = _apply_live_hotkeys(core, settings)
    return {"ok": True, **live}


@router.post("/hotkeys")
async def post_hotkeys(body: dict[str, Any]) -> dict[str, Any]:
    """Save global hotkey settings and live-rebind without restarting the server."""
    body = body if isinstance(body, dict) else {}
    try:
        return await asyncio.to_thread(_post_hotkeys_sync, _core(), body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _extract_docx_bytes(raw: bytes) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
    paras = [t for p in root.iter(f"{ns}p") if (t := "".join(n.text or "" for n in p.iter(f"{ns}t")).strip())]
    return "\n".join(paras)


def _summarize_drop(files_info: list[dict[str, Any]], prompt: str = "") -> str:
    if not files_info:
        return "No readable files were dropped."
    parts: list[str] = []
    for item in files_info[:5]:
        name = item.get("name") or Path(str(item.get("path") or "file")).name
        if item.get("kind") == "image":
            parts.append(f"Image '{name}' ({item.get('bytes', 0)} bytes, {item.get('mime', 'image')})")
        else:
            lines = int(item.get("lines") or 0)
            preview = str(item.get("preview") or "").strip().replace("\n", " ")[:180]
            piece = f"{name} ({lines} lines)"
            if preview:
                piece += f": {preview}"
            parts.append(piece)
    summary = " | ".join(parts)
    if prompt:
        summary = f"[{prompt[:100]}] {summary}"
    return summary[:600]


def _orb_drop_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    from hark.tools.files import fs_read, is_secret_path

    raw_paths = body.get("paths")
    paths = [str(p).strip() for p in raw_paths if str(p).strip()] if isinstance(raw_paths, list) else []
    name = str(body.get("name") or "").strip()
    content_b64 = str(body.get("content_b64") or "").strip()
    mime = str(body.get("mime") or "").strip().lower()
    prompt = str(body.get("prompt") or "").strip()
    want_mission = bool(body.get("start_mission", False))

    if not paths and not content_b64:
        raise ValueError("paths or content_b64 is required")

    # Enforce hard secret blocklist BEFORE emitting or reading anything
    for p in paths[:10]:
        if is_secret_path(p):
            msg = f"Access denied by secret blocklist: {p}"
            core.PROGRESS_BUS.emit("orb", "fail", msg, pct=100, status="error", meta={"gesture": "fail"})
            raise PermissionError(msg)
    if name and is_secret_path(name):
        msg = f"Access denied by secret blocklist: {name}"
        core.PROGRESS_BUS.emit("orb", "fail", msg, pct=100, status="error", meta={"gesture": "fail"})
        raise PermissionError(msg)

    label = f"{len(paths)} file(s)" if paths else (name or "uploaded file")
    core.PROGRESS_BUS.emit("orb", "scanning", f"Scanning {label}...", pct=20, status="working", meta={"gesture": "scanning"})

    settings = core.load_settings()
    fs_ctx = {
        "project_root": str(settings.get("project_root") or ""),
        "fs_access_mode": str(settings.get("fs_access_mode") or "user_home"),
    }
    files_info: list[dict[str, Any]] = []
    errors: list[str] = []

    for p in paths[:10]:
        res = fs_read(p, offset=1, limit=250, ctx=fs_ctx)
        if "error" in res:
            err = str(res["error"])
            if "secret blocklist" in err.lower():
                core.PROGRESS_BUS.emit("orb", "fail", err, pct=100, status="error", meta={"gesture": "fail"})
                raise PermissionError(err)
            errors.append(f"{Path(p).name}: {err}")
            continue
        text = str(res.get("text") or "")
        files_info.append({
            "path": str(res.get("path") or p),
            "name": Path(str(res.get("path") or p)).name,
            "kind": "text",
            "lines": int(res.get("lines") or 0),
            "bytes": len(text.encode("utf-8")),
            "preview": text[:400],
        })

    if content_b64:
        try:
            raw = base64.b64decode(content_b64, validate=True)
        except Exception:
            core.PROGRESS_BUS.emit("orb", "fail", "Invalid base64 upload", pct=100, status="error", meta={"gesture": "fail"})
            raise ValueError("content_b64 is not valid base64") from None
        if len(raw) > _MAX_DROP_BYTES:
            core.PROGRESS_BUS.emit("orb", "fail", "Dropped file exceeds 8 MB limit", pct=100, status="error", meta={"gesture": "fail"})
            raise ValueError("Uploaded file exceeds 8 MB limit")
        fname = name or "dropped-file"
        ext = Path(fname).suffix.lower()
        if mime.startswith("image/") or ext in _IMAGE_EXTS:
            files_info.append({
                "name": fname,
                "kind": "image",
                "mime": mime or f"image/{ext.lstrip('.') or 'png'}",
                "bytes": len(raw),
            })
        elif ext == ".docx":
            try:
                text = _extract_docx_bytes(raw)
            except Exception as exc:
                core.PROGRESS_BUS.emit("orb", "fail", str(exc)[:120], pct=100, status="error", meta={"gesture": "fail"})
                raise ValueError(f"Could not read .docx upload: {exc}") from None
            files_info.append({
                "name": fname,
                "kind": "text",
                "lines": len(text.splitlines()),
                "bytes": len(raw),
                "preview": text[:400],
            })
        else:
            if b"\x00" in raw[:4096]:
                files_info.append({
                    "name": fname,
                    "kind": "binary",
                    "mime": mime or "application/octet-stream",
                    "bytes": len(raw),
                    "preview": f"Binary file ({len(raw)} bytes)",
                })
            else:
                text = raw.decode("utf-8", errors="replace")
                files_info.append({
                    "name": fname,
                    "kind": "text",
                    "lines": len(text.splitlines()),
                    "bytes": len(raw),
                    "preview": text[:400],
                })

    if not files_info:
        err_msg = "; ".join(errors) or "Could not read dropped file(s)"
        core.PROGRESS_BUS.emit("orb", "fail", err_msg[:140], pct=100, status="error", meta={"gesture": "fail"})
        return {"ok": False, "summary": err_msg, "files": [], "mission_id": "", "errors": errors}

    summary = _summarize_drop(files_info, prompt=prompt)
    mission_id = ""
    if want_mission:
        goal = f"{prompt or 'Inspect dropped file(s)'}: {summary}"
        mission_id = core.start_mission(goal)

    core.PROGRESS_BUS.emit(
        "orb",
        "pass",
        summary[:140],
        pct=100,
        status="done",
        meta={"gesture": "pass", "files": [f.get("name", "") for f in files_info], "mission_id": mission_id},
    )
    return {"ok": True, "summary": summary, "files": files_info, "mission_id": mission_id}


@router.post("/orb/drop")
async def post_orb_drop(body: dict[str, Any]) -> dict[str, Any]:
    """Accept dropped file path(s) or base64 uploads on the Floating/Studio Orb (secret-guarded)."""
    body = body if isinstance(body, dict) else {}
    try:
        return await asyncio.to_thread(_orb_drop_sync, _core(), body)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _point_ask_sync(core: Any, body: dict[str, Any]) -> dict[str, Any]:
    from hark.tools.vision import capture_smart

    prompt = str(body.get("prompt") or "").strip()
    core.PROGRESS_BUS.emit(
        "orb", "scanning", "Point & Ask: capturing cursor crop...", pct=20, status="working", meta={"gesture": "scanning"}
    )
    try:
        cap = capture_smart(mode="cursor")
    except Exception as exc:
        err = str(exc) or type(exc).__name__
        core.PROGRESS_BUS.emit("orb", "fail", err[:140], pct=100, status="error", meta={"gesture": "fail"})
        return {
            "ok": False,
            "mode": "cursor",
            "window": "",
            "bytes": 0,
            "image": "",
            "error": err,
        }
    window = str(cap.get("window") or "")
    nbytes = int(cap.get("bytes") or 0)
    image = str(cap.get("image") or "")
    mime = str(cap.get("mime") or "image/jpeg")
    core.PROGRESS_BUS.emit(
        "orb",
        "pass",
        f"Cursor crop ready ({window or 'screen'})",
        pct=100,
        status="done",
        meta={"gesture": "pass", "mode": "cursor", "window": window, "bytes": nbytes},
    )
    return {
        "ok": True,
        "mode": "cursor",
        "window": window,
        "bytes": nbytes,
        "image": image,
        "mime": mime,
        **({"prompt": prompt} if prompt else {}),
    }


@router.post("/orb/point_ask")
async def post_orb_point_ask(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Capture Cursor Focus Crop for Point & Ask (gracefully handles headless environments)."""
    payload = body if isinstance(body, dict) else {}
    return await asyncio.to_thread(_point_ask_sync, _core(), payload)


def _toggle_overlay_sync(core: Any, enabled: Optional[bool] = None) -> dict[str, Any]:
    """Lazily import hark.overlay ONLY when toggled so 0 RAM is consumed when unused."""
    try:
        import importlib
        overlay_mod = importlib.import_module("hark.overlay")
    except Exception as exc:
        return {"ok": False, "running": False, "error": f"Floating overlay unavailable: {exc}"}

    ctrl = getattr(overlay_mod, "OVERLAY", None)
    if ctrl is None:
        ctrl = overlay_mod.FloatingOrbOverlay()
        overlay_mod.OVERLAY = ctrl

    if getattr(ctrl, "on_drop", None) is None:
        ctrl.on_drop = lambda paths: _orb_drop_sync(core, {"paths": paths})
    if getattr(ctrl, "on_toggle_call", None) is None:
        ctrl.on_toggle_call = lambda: (
            core.COMMAND_BUS.push("toggle_call", source="overlay")
            if getattr(core, "COMMAND_BUS", None) is not None
            else None
        )
    if getattr(ctrl, "on_approval", None) is None:
        ctrl.on_approval = lambda aid, approve: _answer_approval_sync(core, aid, approve, source="ui_click")

    try:
        if enabled is True:
            ctrl.start()
        elif enabled is False:
            ctrl.stop()
        else:
            ctrl.toggle()
        running = bool(ctrl.is_running())
    except Exception as exc:
        return {"ok": False, "running": False, "error": str(exc)}

    try:
        core.save_settings({"orb_floating": running})
    except Exception:
        pass
    return {"ok": True, "running": running}


@router.post("/orb/overlay/toggle")
async def post_orb_overlay_toggle(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Lazily start or stop the always-on-top Floating Desktop Orb (0 RAM until turned on)."""
    payload = body if isinstance(body, dict) else {}
    enabled = bool(payload["enabled"]) if "enabled" in payload and payload["enabled"] is not None else None
    return await asyncio.to_thread(_toggle_overlay_sync, _core(), enabled)


# ── Unified Reusable Forge endpoints (Wave 2) ────────────────────────────────────────────────────

def _strip_client_approval_fields(data: dict[str, Any]) -> dict[str, Any]:
    clean = dict(data)
    for k in ("approved", "approval_source", "approval_ctx"):
        clean.pop(k, None)
    return clean


@router.get("/forge")
async def get_forge(kind: Optional[str] = None) -> dict[str, Any]:
    """List Unified Forge items, health telemetry, prune candidates, and Watch & Learn status."""
    from hark.forge.store import FORGE_STORE
    from hark.forge.watcher import WATCH_LEARNER

    items = await asyncio.to_thread(FORGE_STORE.list_items, kind)
    cands = await asyncio.to_thread(FORGE_STORE.prune_candidates)
    return {
        "items": items,
        "count": len(items),
        "prune_candidates": cands,
        "watcher": WATCH_LEARNER.status(),
    }


@router.get("/forge/{item_id}")
async def get_forge_item(item_id: str) -> dict[str, Any]:
    from hark.forge.store import FORGE_STORE

    item = await asyncio.to_thread(FORGE_STORE.get_item, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Forge item '{item_id}' not found.")
    snaps = await asyncio.to_thread(FORGE_STORE.list_snapshots, item_id)
    return {"item": item, "snapshots": snaps}


@router.post("/forge/run")
async def post_forge_run(request: Request, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    _require_loopback_credential_write(request)
    payload = _strip_client_approval_fields(body if isinstance(body, dict) else {})
    params = payload.get("params") if isinstance(payload.get("params"), (dict, str)) else {}
    tool_args = {
        "action": "run",
        "id": str(payload.get("id") or ""),
        "query": str(payload.get("query") or ""),
        "kind": str(payload.get("kind") or ""),
        "params": params if isinstance(params, str) else json.dumps(params, ensure_ascii=False),
    }
    return await asyncio.to_thread(_core().run_server_tool, "forge", tool_args, {})


@router.post("/forge/create")
async def post_forge_create(request: Request, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    _require_loopback_credential_write(request)
    payload = _strip_client_approval_fields(body if isinstance(body, dict) else {})
    tool_args = {
        "action": "create",
        "id": str(payload.get("id") or ""),
        "kind": str(payload.get("kind") or ""),
        "params": json.dumps(payload, ensure_ascii=False),
    }
    return await asyncio.to_thread(_core().run_server_tool, "forge", tool_args, {})


@router.post("/forge/{item_id}/rollback")
async def post_forge_rollback(request: Request, item_id: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    _require_loopback_credential_write(request)
    from hark.forge.store import FORGE_STORE

    payload = body if isinstance(body, dict) else {}
    ver = payload.get("version")
    try:
        return await asyncio.to_thread(
            FORGE_STORE.rollback_item, item_id, version=int(ver) if ver is not None else None
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.delete("/forge/{item_id}")
async def delete_forge_item(request: Request, item_id: str) -> dict[str, Any]:
    _require_loopback_credential_write(request)
    from hark.forge.store import FORGE_STORE

    try:
        return await asyncio.to_thread(FORGE_STORE.delete_item, item_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/forge/watch")
async def post_forge_watch(request: Request, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    _require_loopback_credential_write(request)
    from hark.forge.watcher import WATCH_LEARNER

    payload = body if isinstance(body, dict) else {}
    act = str(payload.get("action") or "status").strip().lower()
    if act == "start":
        return await asyncio.to_thread(
            WATCH_LEARNER.start,
            name=str(payload.get("name") or "custom_routine"),
            trigger=str(payload.get("trigger") or ""),
        )
    if act == "stop":
        return await asyncio.to_thread(WATCH_LEARNER.stop)
    return WATCH_LEARNER.status()
