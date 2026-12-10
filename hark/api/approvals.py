"""Approvals, UI Click Proofs, Edit Decisions, and Tool Execution domain router."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from hark.http import HttpError, Request, Router

_PRIVILEGED_TOOL_CONTEXT_KEYS = frozenset({
    "approved", "approval_source", "approval_ctx", "mission", "settings",
    "scope_grant", "forge_brain", "forge_store", "verify_after_act",
    "expected_digest", "trimtok_kind",
})


def _sanitize_tool_context(raw: Any) -> Optional[dict[str, Any]]:
    """Strip host-only authorization/execution keys from client-supplied /tool context."""
    if not isinstance(raw, dict):
        return None
    return {k: v for k, v in raw.items() if str(k) not in _PRIVILEGED_TOOL_CONTEXT_KEYS}


def _result_preview(res: Any) -> str:
    if isinstance(res, dict):
        if res.get("error"):
            return f"error: {str(res['error'])[:140]}"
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


def build_approvals_router(
    core_fn: Callable[[], Any],
    require_ui_session_fn: Callable[[Request, Any], str],
    require_ui_click_fn: Callable[[Request, Any], str],
) -> Router:
    """Register `/edit/*`, `/tool`, and `/approvals*` routes on a standalone Router."""
    r = Router()

    @r.post("/edit/proof")
    async def post_edit_proof(body: dict[str, Any], request: Request) -> dict[str, Any]:
        """Issue a single-use proof bound to the parked edit and verified UI session."""
        core = core_fn()
        session_id = require_ui_click_fn(request, core)
        payload = body if isinstance(body, dict) else {}
        try:
            issued = await asyncio.to_thread(
                core.issue_edit_proof, str(payload.get("id") or ""), session_id=session_id,
                approve=bool(payload.get("approve", True)),
            )
            return {"ok": True, "approval_proof": issued["proof"], "expires_at": issued["expires_at"]}
        except KeyError as exc:
            raise HttpError(404, str(exc)) from None
        except ValueError as exc:
            raise HttpError(409, str(exc)) from None

    @r.post("/edit/answer")
    async def post_edit_answer(body: dict[str, Any], request: Request) -> dict[str, Any]:
        """Apply or deny the parked edit; Tier 2 keeps voice approval, click-only edits require proof."""
        core = core_fn()
        payload = body if isinstance(body, dict) else {}
        approve = bool(payload.get("approve"))
        edit_id = str(payload.get("id") or "")
        source = str(payload.get("source") or "").strip().lower()
        click_only = await asyncio.to_thread(core.edit_requires_click, edit_id)
        if click_only and source != "ui_click":
            raise HttpError(403, "This file edit requires an explicit UI click.")
        if source == "ui_click":
            session_id = require_ui_session_fn(request, core)
            try:
                await asyncio.to_thread(
                    core.verify_edit_proof, edit_id, payload.get("approval_proof"),
                    session_id=session_id, approve=approve,
                )
            except (PermissionError, KeyError, ValueError) as exc:
                raise HttpError(403, str(exc)) from None
        elif source != "voice":
            raise HttpError(403, "File edit decision must come from voice or a verified UI click.")
        return {"ok": True, **await asyncio.to_thread(core.answer_edit, approve, edit_id)}

    @r.post("/tool")
    async def run_tool(body: dict[str, Any]) -> dict[str, Any]:
        name = str((body or {}).get("name") or "")
        args = (body or {}).get("args") or {}
        if not isinstance(args, dict):
            raise HttpError(400, "args must be an object")
        context = _sanitize_tool_context((body or {}).get("context"))
        result = await asyncio.to_thread(core_fn().run_server_tool, name, args, context)
        return {"ok": "error" not in result, "result": result}

    @r.get("/approvals")
    async def get_approvals() -> dict[str, Any]:
        items = [item.to_dict() for item in core_fn().APPROVAL_QUEUE.list_pending()]
        return {"ok": True, "pending": items}

    @r.post("/approvals/{approval_id}/proof")
    async def post_approval_proof(
        approval_id: str, request: Request, body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        core = core_fn()
        session_id = require_ui_click_fn(request, core)
        payload = body if isinstance(body, dict) else {}
        try:
            issued = await asyncio.to_thread(
                core.APPROVAL_QUEUE.issue_proof, approval_id, session_id=session_id,
                approve=bool(payload.get("approve", True)),
            )
            return {"ok": True, "approval_proof": issued["proof"], "expires_at": issued["expires_at"]}
        except KeyError as exc:
            raise HttpError(404, str(exc)) from None
        except ValueError as exc:
            raise HttpError(409, str(exc)) from None

    @r.post("/approvals/answer")
    async def post_approvals_answer(body: dict[str, Any], request: Request) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        approval_id = str(body.get("id") or body.get("approval_id") or "").strip()
        if not approval_id:
            raise HttpError(400, "id is required")
        approve = bool(body.get("approve"))
        scope_grant = bool(body.get("scope_grant"))
        source = str(body.get("source") or "").strip() or "unknown"
        proof = str(body.get("approval_proof") or "").strip() or None
        session_id = None
        if proof or scope_grant or source == "ui_click":
            session_id = require_ui_session_fn(request, core_fn())
        try:
            return await asyncio.to_thread(
                _answer_approval_sync, core_fn(), approval_id, approve, source,
                scope_grant=scope_grant, proof=proof, session_id=session_id,
            )
        except PermissionError as exc:
            raise HttpError(403, str(exc)) from None
        except KeyError as exc:
            raise HttpError(404, str(exc)) from None
        except ValueError as exc:
            raise HttpError(409, str(exc)) from None

    @r.post("/approvals/scopes/clear")
    async def post_approvals_scopes_clear() -> dict[str, Any]:
        scopes = getattr(core_fn(), "APPROVAL_SCOPES", None)
        cleared = int(scopes.clear()) if scopes is not None else 0
        return {"ok": True, "cleared": cleared}

    return r
