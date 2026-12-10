"""hark backend routes, mounted at ``/api/plugins/hark/``.

Shared by the Desktop half (``ctx.rest``) and the web dashboard tab (``fetchJSON``). Every
request runs inside the requesting profile's scope (the dashboard mount binds it), so the key,
settings and memory all resolve per profile. The Gemini key never leaves this process: the client
gets a single-use ephemeral token whose constraints lock the whole voice session.
"""

from __future__ import annotations

import asyncio
import ipaddress
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable, NoReturn, Optional

from hark.http import HttpError, Request, Router, stream_response

_PLUGIN_ROOT = Path(__file__).resolve().parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from hark.api import (  # noqa: E402
    build_approvals_router,
    build_dictate_router,
    build_forge_router,
    build_hotkeys_router,
    build_mcp_router,
    build_missions_router,
    build_orb_router,
    build_telemetry_router,
)
from hark.api.approvals import _answer_approval_sync, _sanitize_tool_context  # noqa: E402,F401
from hark.api.forge import _strip_client_approval_fields  # noqa: E402,F401
from hark.api.hotkeys import _apply_live_hotkeys, register_hotkey_hooks as _register_hotkey_hooks_impl  # noqa: E402
from hark.api.orb import answer_overlay_approval as _orb_answer_overlay_approval  # noqa: E402

from hark_credentials import (
    CredentialStoreUnavailable,
    credential_store_status,
    delete_gemini_live_api_key,
    set_gemini_live_api_key,
)

_CORE_PATH = Path(__file__).resolve().parent / "hark_core.py"
_CORE_NAME = "hark_core"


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


router = Router()

# A runaway reconnect loop must not mint ephemeral tokens without limit. Generous on purpose:
# a healthy call mints once, and a dropped one retries a handful of times.
SESSION_MINTS_PER_MINUTE = 20
_session_mints: list[float] = []


def _session_slot() -> None:
    now = time.monotonic()
    while _session_mints and now - _session_mints[0] > 60:
        _session_mints.pop(0)
    if len(_session_mints) >= SESSION_MINTS_PER_MINUTE:
        raise HttpError(429, "Too many call starts in a minute. Wait a moment, then try again.")
    _session_mints.append(now)


def _raise(exc: Exception) -> NoReturn:
    core = _core()
    if isinstance(exc, core.GeminiApiError):
        status = int(getattr(exc, "status", 0) or 0)
        code = status if 400 <= status < 600 else 502
        raise HttpError(code, str(exc)) from None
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
        raise HttpError(403, "A verified HARK UI session is required.")
    return session_id


def _require_ui_click(request: Request, core: Any = None) -> str:
    if str(request.headers.get("X-Hark-UI-Action") or "").strip().lower() != "click":
        raise HttpError(403, "An explicit UI click is required.")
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
        raise HttpError(403, "Credential changes are only allowed from this device.")

    origin = request.headers.get("origin", "")
    if origin:
        from urllib.parse import urlsplit
        origin_host = (urlsplit(origin).hostname or "").lower()
        if origin_host not in {"localhost", "127.0.0.1", "::1"}:
            raise HttpError(403, "Credential changes require a localhost origin.")


@router.get("/setup/status")
async def get_setup_status() -> dict[str, Any]:
    """Return setup readiness and credential-store capability without exposing any secret."""
    core = _core()
    key, source = await asyncio.to_thread(core.resolve_api_key)
    return {
        "ok": True,
        "host_mode": "standalone",
        "configured": bool(key),
        "key_source": source or "",
        "credential_store": await asyncio.to_thread(credential_store_status),
    }


@router.post("/setup/credentials")
async def post_setup_credentials(body: dict[str, Any], request: Request) -> dict[str, Any]:
    """Store a Gemini Live key in the OS credential manager; never echo or persist it in config."""
    _require_loopback_credential_write(request)
    payload = body if isinstance(body, dict) else {}
    value = payload.get("api_key")
    try:
        await asyncio.to_thread(set_gemini_live_api_key, value)
    except ValueError as exc:
        raise HttpError(400, str(exc)) from None
    except CredentialStoreUnavailable as exc:
        raise HttpError(503, str(exc)) from None
    key, source = await asyncio.to_thread(_core().resolve_api_key)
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
    try:
        removed = await asyncio.to_thread(delete_gemini_live_api_key)
    except CredentialStoreUnavailable as exc:
        raise HttpError(503, str(exc)) from None
    key, source = await asyncio.to_thread(_core().resolve_api_key)
    return {"ok": True, "removed": bool(removed), "configured": bool(key), "key_source": source or ""}


@router.get("/look")
async def get_look(mode: Optional[str] = None) -> dict[str, Any]:
    """One screenshot (optional ?mode=window|cursor|desktop), only when screen look is on."""
    if mode is not None:
        return await asyncio.to_thread(_core().capture_screen, 1280, mode)
    return await asyncio.to_thread(_core().capture_screen)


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


@router.get("/memory")
async def get_memory() -> dict[str, Any]:
    return await asyncio.to_thread(_core().memory_state)


@router.get("/memory/inventory")
async def get_memory_inventory() -> dict[str, Any]:
    """Read-only ownership/capability inventory; never reads memory contents."""
    return await asyncio.to_thread(_core().memory_inventory)


@router.post("/settings")
async def post_settings(body: dict[str, Any]) -> dict[str, Any]:
    """Change any writable setting from the call screen, through the standalone config writer."""
    patch = body or {}
    try:
        settings = await asyncio.to_thread(_core().save_settings, patch)
    except ValueError as exc:
        raise HttpError(400, str(exc)) from None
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
        raise HttpError(400, "settings object is required")
    core = _core()
    try:
        settings = await asyncio.to_thread(core.import_settings, payload)
    except ValueError as exc:
        raise HttpError(400, str(exc)) from None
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
        raise HttpError(400, str(exc)) from None
    return {"ok": True, "settings": settings}


@router.delete("/persona/{name}")
async def remove_persona(name: str) -> dict[str, Any]:
    try:
        settings = await asyncio.to_thread(_core().delete_persona, name)
    except ValueError as exc:
        raise HttpError(400, str(exc)) from None
    return {"ok": True, "settings": settings}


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
async def stream_events(request: Request, since: int = 0, max_events: int = 0):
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

    return stream_response(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── v3 Autonomous Missions (mounted from hark.api.missions) ───────────────────────────────────────
router.mount("", build_missions_router(_core))


# ── v3 Brain, Trinity, MCP & Evolution ──────────────────────────────────────────────────────────

@router.post("/brain/test")
async def post_brain_test(body: dict[str, Any]) -> dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    core = _core()
    try:
        client = await asyncio.to_thread(core.get_brain_client, None, body)
        res = await asyncio.to_thread(client.test_connection)
    except ValueError as exc:
        raise HttpError(400, str(exc)) from None
    return res


@router.get("/trinity")
async def get_trinity() -> dict[str, Any]:
    return {"ok": True, **await asyncio.to_thread(_core().trinity_info)}


# MCP endpoints mounted from hark.api.mcp
router.mount("", build_mcp_router(_core))


def register_hotkey_hooks(
    *,
    rebind_fn: Optional[Callable[[bool, dict[str, str]], dict[str, Any]]] = None,
    status_fn: Optional[Callable[[], dict[str, Any]]] = None,
) -> None:
    """Attach live hotkey rebind/status callbacks from the standalone server."""
    _register_hotkey_hooks_impl(_core, rebind_fn=rebind_fn, status_fn=status_fn)


def _answer_overlay_approval(core: Any, approval_id: str, approve: bool) -> Optional[dict[str, Any]]:
    """Answer a pending approval from the native Floating Orb with a single-use proof."""
    return _orb_answer_overlay_approval(
        core, approval_id, approve, answer_approval_fn=_answer_approval_sync,
    )


# ── Mounted domain sub-routers ──────────────────────────────────────────────────────────────────
router.mount("", build_approvals_router(_core, _require_ui_session, _require_ui_click))
router.mount("", build_telemetry_router(_core))
router.mount("", build_dictate_router(_core))
router.mount("", build_hotkeys_router(_core))
router.mount("", build_orb_router(_core, _answer_approval_sync))
router.mount("", build_forge_router(_core, _require_loopback_credential_write))
