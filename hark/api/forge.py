"""Unified Forge & Self-Evolution domain router."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

from hark.http import HttpError, Request, Router


def _strip_client_approval_fields(data: dict[str, Any]) -> dict[str, Any]:
    clean = dict(data)
    for k in ("approved", "approval_source", "approval_ctx"):
        clean.pop(k, None)
    return clean


def build_forge_router(
    core_fn: Callable[[], Any],
    require_loopback_write_fn: Callable[[Request], None],
) -> Router:
    """Register `/evolution*` and `/forge*` routes on a standalone Router."""
    r = Router()

    @r.get("/evolution")
    async def get_evolution() -> dict[str, Any]:
        evo = core_fn().get_evolution_engine()
        return {
            "ok": True,
            "incidents": await asyncio.to_thread(evo.list_incidents, 50),
            "ledger": await asyncio.to_thread(evo.ledger_entries, 100),
            "lessons": await asyncio.to_thread(evo.list_lessons, 100),
            "dictionary": await asyncio.to_thread(evo.load_dictionary),
        }

    @r.post("/evolution/promote/{fingerprint}")
    async def post_evolution_promote(fingerprint: str) -> dict[str, Any]:
        evo = core_fn().get_evolution_engine()
        res = await asyncio.to_thread(evo.promote_incident_to_lesson, fingerprint)
        if not res.get("ok"):
            code = 404 if res.get("reason") == "incident_not_found" else 400
            raise HttpError(code, res.get("reason") or "Promote failed")
        return res

    @r.post("/evolution/rollback/{entry_id}")
    async def post_evolution_rollback(entry_id: str) -> dict[str, Any]:
        evo = core_fn().get_evolution_engine()
        res = await asyncio.to_thread(evo.rollback_evolution, entry_id)
        if not res.get("ok"):
            code = 404 if "Unknown evolution entry" in str(res.get("error") or "") else 400
            raise HttpError(code, res.get("error") or "Rollback failed")
        return res

    @r.get("/forge")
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

    @r.get("/forge/{item_id}")
    async def get_forge_item(item_id: str) -> dict[str, Any]:
        from hark.forge.store import FORGE_STORE

        item = await asyncio.to_thread(FORGE_STORE.get_item, item_id)
        if item is None:
            raise HttpError(404, f"Forge item '{item_id}' not found.")
        snaps = await asyncio.to_thread(FORGE_STORE.list_snapshots, item_id)
        return {"item": item, "snapshots": snaps}

    @r.post("/forge/run")
    async def post_forge_run(request: Request, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        require_loopback_write_fn(request)
        payload = _strip_client_approval_fields(body if isinstance(body, dict) else {})
        params = payload.get("params") if isinstance(payload.get("params"), (dict, str)) else {}
        tool_args = {
            "action": "run",
            "id": str(payload.get("id") or ""),
            "query": str(payload.get("query") or ""),
            "kind": str(payload.get("kind") or ""),
            "params": params if isinstance(params, str) else json.dumps(params, ensure_ascii=False),
        }
        return await asyncio.to_thread(core_fn().run_server_tool, "forge", tool_args, {})

    @r.post("/forge/create")
    async def post_forge_create(request: Request, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        require_loopback_write_fn(request)
        payload = _strip_client_approval_fields(body if isinstance(body, dict) else {})
        tool_args = {
            "action": "create",
            "id": str(payload.get("id") or ""),
            "kind": str(payload.get("kind") or ""),
            "instruction": str(payload.get("instruction") or ""),
            "params": json.dumps(payload, ensure_ascii=False),
        }
        return await asyncio.to_thread(core_fn().run_server_tool, "forge", tool_args, {})

    @r.post("/forge/{item_id}/rollback")
    async def post_forge_rollback(
        request: Request, item_id: str, body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        require_loopback_write_fn(request)
        from hark.forge.store import FORGE_STORE

        payload = body if isinstance(body, dict) else {}
        ver = payload.get("version")
        try:
            return await asyncio.to_thread(
                FORGE_STORE.rollback_item, item_id, version=int(ver) if ver is not None else None
            )
        except FileNotFoundError as exc:
            raise HttpError(404, str(exc)) from None
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None

    @r.delete("/forge/{item_id}")
    async def delete_forge_item(request: Request, item_id: str) -> dict[str, Any]:
        require_loopback_write_fn(request)
        from hark.forge.store import FORGE_STORE

        try:
            return await asyncio.to_thread(FORGE_STORE.delete_item, item_id)
        except FileNotFoundError as exc:
            raise HttpError(404, str(exc)) from None
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None

    @r.post("/forge/watch")
    async def post_forge_watch(request: Request, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        require_loopback_write_fn(request)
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

    return r
