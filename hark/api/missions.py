"""Autonomous Missions & Specialist Agents domain router."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from hark.http import HttpError, Router


def build_missions_router(core_fn: Callable[[], Any]) -> Router:
    """Register `/agents` and `/missions*` endpoints on a standalone Router."""
    r = Router()

    @r.get("/agents")
    async def get_agents() -> dict[str, Any]:
        """Discover available specialist profiles and their public tool scopes."""
        return {"ok": True, "agents": core_fn().list_agents()}

    @r.get("/missions")
    async def get_missions() -> dict[str, Any]:
        return {"ok": True, "missions": core_fn().MISSION_RUNNER.list_missions()}

    @r.post("/missions")
    async def post_missions(body: dict[str, Any]) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise HttpError(400, "goal is required")
        try:
            max_steps = max(1, min(int(body.get("max_steps") or 20), 50))
        except (TypeError, ValueError):
            max_steps = 20
        core = core_fn()
        requested_agent = str(body.get("agent_id") or "").strip() or None
        try:
            mission_kwargs: dict[str, Any] = {"max_steps": max_steps}
            if requested_agent is not None:
                mission_kwargs["agent_id"] = requested_agent
            mid = await asyncio.to_thread(core.start_mission, goal, **mission_kwargs)
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None
        rec = core.MISSION_RUNNER.get_mission(mid)
        return {
            "ok": True,
            "mission_id": mid,
            "agent_id": rec.agent_id if rec else "",
            "mission": rec.to_dict() if rec else {"id": mid},
        }

    @r.post("/missions/{mission_id}/steer")
    async def post_mission_steer(mission_id: str, body: dict[str, Any]) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        instruction = str(body.get("instruction") or "").strip()
        if not instruction:
            raise HttpError(400, "instruction is required")
        runner = core_fn().MISSION_RUNNER
        rec = runner.get_mission(mission_id)
        if rec is None:
            raise HttpError(404, f"Unknown mission '{mission_id}'")
        steered = runner.steer(mission_id, instruction)
        return {"ok": True, "steered": steered, "mission": rec.to_dict()}

    @r.post("/missions/{mission_id}/cancel")
    async def post_mission_cancel(mission_id: str) -> dict[str, Any]:
        runner = core_fn().MISSION_RUNNER
        rec = runner.get_mission(mission_id)
        if rec is None:
            raise HttpError(404, f"Unknown mission '{mission_id}'")
        cancelled = runner.cancel(mission_id)
        return {"ok": True, "cancelled": cancelled, "cancel_requested": cancelled, "mission": rec.to_dict()}

    @r.post("/missions/{mission_id}/rollback")
    async def post_mission_rollback(mission_id: str) -> dict[str, Any]:
        runner = core_fn().MISSION_RUNNER
        if runner.get_mission(mission_id) is None:
            raise HttpError(404, f"Unknown mission '{mission_id}'")
        res = await asyncio.to_thread(runner.rollback, mission_id)
        if not res.get("ok") and "still running" in str(res.get("error") or "").lower():
            raise HttpError(409, res["error"])
        return {"ok": bool(res.get("ok")), **res}

    return r
