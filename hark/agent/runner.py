"""Autonomous Long-Running Mission Runner for hark v3.

Background daemon-thread mission loop (<300ms return) with Playbook injection,
mid-flight steering, Tier 2/4 approval pause/resume, 3-strike guard, and
1-click multi-file rollback (MissionSnapshot).
"""

from __future__ import annotations

import inspect
import json
import os
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from hark.agent.mission_state import (
    MissionJournal,
    MissionRecord,
    MissionSnapshot,
    MissionState,
    TERMINAL_STATES,
    _PERSIST_OUTPUT_CHARS,
    _atomic_write,
    _canonical_digest,
    _default_hark_home,
    _default_snapshot_root,
    _persist_step,
    _sha256,
    _verification_status,
)

_PATH_KEYS = ("path", "file_path", "target_file", "filename", "filepath")
# These mutate without a path argument, so a snapshot cannot cover them.
_UNCOVERED_TOOLS = frozenset({"shell", "act", "browser", "mission"})

def _emit(bus: Any, kind: str, step: str, detail: str, pct: Optional[int] = None, status: str = "working", meta: Optional[dict[str, Any]] = None) -> None:
    if bus is not None:
        try:
            bus.emit(kind, step, detail, pct=pct, status=status, meta=meta)
        except Exception:
            pass

def _candidate_paths(args: dict[str, Any]) -> list[Path]:
    if not isinstance(args, dict):
        return []
    return [Path(v) for v in ([args.get(k) for k in _PATH_KEYS] + list(args.get("paths") or ())) if isinstance(v, (str, Path)) and str(v).strip()]

def _call_brain(
    brain: Any,
    messages: list[dict[str, Any]],
    system: str,
    tools: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    fn = brain.chat if hasattr(brain, "chat") and callable(brain.chat) else brain
    if tools:
        try:
            resp = fn(messages, tools=tools, system=system)
        except TypeError:
            resp = fn(messages, system=system)
    else:
        resp = fn(messages, system=system)
    return resp if isinstance(resp, dict) else {"text": str(resp or ""), "tool_calls": []}

def _call_tool(
    executor: Callable[..., Any], name: str, args: dict[str, Any], approved: bool = False,
    approval_source: Optional[str] = None,
) -> Any:
    if not approved:
        return executor(name, args)
    try:
        parameters = inspect.signature(executor).parameters
    except (TypeError, ValueError):
        return executor(name, {**args, "_approved": True})
    accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
    kwargs: dict[str, Any] = {}
    approved_param = parameters.get("approved")
    if accepts_kwargs or (approved_param and approved_param.kind != inspect.Parameter.POSITIONAL_ONLY):
        kwargs["approved"] = True
    source_param = parameters.get("approval_source")
    if approval_source is not None and (
        accepts_kwargs or (source_param and source_param.kind != inspect.Parameter.POSITIONAL_ONLY)
    ):
        kwargs["approval_source"] = approval_source
    if kwargs:
        return executor(name, args, **kwargs)
    return executor(name, {**args, "_approved": True})


class MissionRunner:
    """Thread-safe autonomous mission orchestrator with rollback & approval pause."""

    def __init__(
        self,
        snapshot_root: Optional[Path] = None,
        strike_limit: int = 3,
        journal_path: Optional[Path] = None,
        restore_on_init: bool = True,
        incident_callback: Optional[Callable[[str, str, dict[str, Any], dict[str, Any]], Any]] = None,
    ) -> None:
        self._snapshot_root = Path(snapshot_root) if snapshot_root is not None else None
        self._strike_limit = max(2, int(strike_limit))
        self._incident_callback = incident_callback
        self._lock, self._missions = threading.Lock(), {}
        if journal_path is None:
            journal_base = self._snapshot_root.parent if self._snapshot_root is not None else _default_hark_home()
            journal_path = journal_base / "missions.sqlite3"
        self._journal = MissionJournal(Path(journal_path))
        if restore_on_init:
            self._restore_missions()

    def _persist(self, rec: MissionRecord) -> None:
        self._journal.save(rec)

    def _notify_incident(
        self, rec: MissionRecord, tool_name: str, error: str,
        args: dict[str, Any], step_idx: int, call_idx: int,
    ) -> None:
        """Forward failed mission tool calls using metadata only; callback failures stay fail-open."""
        if self._incident_callback is None:
            return
        context = {
            "source": "mission_runner",
            "mission_id": rec.id,
            "step": int(step_idx),
            "call_index": int(call_idx),
        }
        safe_args = {
            "__argument_keys": sorted(str(key)[:80] for key in (args or {}).keys())[:40],
        }
        try:
            self._incident_callback(tool_name, error, safe_args, context)
        except Exception:
            pass

    def _begin_tool_invocation(
        self, rec: MissionRecord, tool_name: str, args: dict[str, Any],
        step_idx: int, call_idx: int, call_id: str = "",
    ) -> dict[str, Any]:
        """Persist an in-flight marker before dispatch; store digests, never raw call data."""
        now = time.time()
        safe_args = args if isinstance(args, dict) else {}
        args_digest = _canonical_digest(safe_args)
        identity = {
            "mission_id": rec.id,
            "step": int(step_idx),
            "call_index": int(call_idx),
            "tool": str(tool_name or "")[:120],
            "args_digest": args_digest,
        }
        invocation = {
            "id": f"inv-{uuid.uuid4().hex[:12]}",
            "sequence": len(rec.tool_invocations) + 1,
            "step": int(step_idx),
            "call_index": int(call_idx),
            "tool": str(tool_name or "")[:120],
            "call_id": str(call_id or "")[:128],
            "argument_keys": sorted(str(key)[:80] for key in safe_args)[:40],
            "args_digest": args_digest,
            # Correlation fingerprint only; dispatchers are not assumed to deduplicate it.
            "correlation_key": _canonical_digest(identity),
            "state": "in_progress",
            "attempt_count": 1,
            "created_at": now,
            "started_at": now,
            "last_started_at": now,
            "updated_at": now,
            "finished_at": None,
            "result_digest": "",
            "result_keys": [],
            "verification_status": "not_provided",
            "outcome": "",
            "error_code": "",
        }
        rec.tool_invocations.append(invocation)
        self._persist(rec)
        return invocation

    def _set_tool_invocation_state(
        self, rec: MissionRecord, invocation: dict[str, Any], state: str,
        output: Any = None, *, increment_attempt: bool = False,
    ) -> None:
        """Durably record a tool-call transition without duplicating sensitive payloads."""
        now = time.time()
        invocation["state"] = str(state)
        invocation["updated_at"] = now
        if state == "in_progress":
            if increment_attempt:
                invocation["attempt_count"] = int(invocation.get("attempt_count") or 0) + 1
            invocation["last_started_at"] = now
            invocation["finished_at"] = None
        elif state in {"succeeded", "failed", "not_executed", "unknown"}:
            invocation["finished_at"] = now

        if isinstance(output, dict):
            invocation["result_digest"] = _canonical_digest(output)
            invocation["result_keys"] = sorted(str(key)[:80] for key in output)[:40]
            invocation["verification_status"] = _verification_status(output)
            invocation["outcome"] = str(output.get("outcome") or "")[:80]
            invocation["error_code"] = str(output.get("code") or "")[:80]
        self._persist(rec)

    def _restore_missions(self) -> None:
        """Restore durable history; any non-terminal mission is interrupted, never auto-resumed."""
        for payload in self._journal.load_all():
            mission_id = str(payload.get("id") or "")
            if not mission_id:
                continue
            try:
                state = MissionState(str(payload.get("state") or MissionState.INTERRUPTED.value))
            except ValueError:
                state = MissionState.INTERRUPTED
            rec = MissionRecord(
                id=mission_id,
                goal=str(payload.get("goal") or ""),
                agent_id=str(payload.get("agent_id") or "generalist"),
                snapshot=MissionSnapshot(mission_id, self._snapshot_root),
            )
            rec.state = state
            rec.steps = list(payload.get("steps") or [])
            rec.tool_invocations = [
                dict(item) for item in (payload.get("tool_invocations") or [])
                if isinstance(item, dict)
            ]
            recovered_invocation = False
            recovered_at = time.time()
            for invocation in rec.tool_invocations:
                if str(invocation.get("state") or "") == "in_progress":
                    invocation["state"] = "unknown"
                    invocation["updated_at"] = recovered_at
                    invocation["recovered_at"] = recovered_at
                    invocation["recovery_note"] = (
                        "Process restarted during tool execution; the external outcome may have applied. "
                        "Do not replay automatically."
                    )
                    recovered_invocation = True
            rec.result = str(payload.get("result") or "")
            rec.error = str(payload.get("error") or "")
            rec.playbook = str(payload.get("playbook") or "")
            pending = payload.get("pending_approval")
            rec.pending_approval = pending if isinstance(pending, dict) else None
            rec.steering_notes = [str(x) for x in (payload.get("steering_notes") or [])]
            rec.created_at = float(payload.get("created_at") or time.time())
            rec.updated_at = float(payload.get("updated_at") or rec.created_at)
            rec._cancel_flag = bool(payload.get("cancel_requested"))
            if state not in TERMINAL_STATES:
                rec.state = MissionState.INTERRUPTED
                prior = state.value
                interruption = f"Process restarted while mission was {prior}; automatic resume is disabled."
                rec.error = f"{rec.error} {interruption}".strip()
                rec.updated_at = time.time()
                self._persist(rec)
            elif recovered_invocation:
                rec.updated_at = recovered_at
                self._persist(rec)
            rec._done_ev.set()
            with self._lock:
                self._missions[mission_id] = rec

    def start_mission(
        self, goal: str, brain: Any, tool_executor: Callable[..., Any],
        skill_loader: Optional[Callable[[str], Any]] = None, progress_bus: Any = None,
        approval_queue: Any = None, max_steps: int = 20,
        verifier: Optional[Callable[[MissionRecord], tuple[bool, str]]] = None,
        tools: Optional[list[dict[str, Any]]] = None,
        agent_id: str = "generalist",
        system_prompt: str = "",
        allowed_tools: Optional[frozenset[str]] = None,
        allowed_tool_actions: Optional[dict[str, frozenset[str]]] = None,
    ) -> str:
        """Start mission in background daemon thread; returns mission_id immediately (<300ms)."""
        mid = f"mission-{uuid.uuid4().hex[:10]}"
        rec = MissionRecord(id=mid, goal=str(goal or "").strip(), agent_id=str(agent_id or "generalist"), snapshot=MissionSnapshot(mid, self._snapshot_root), _approval_queue=approval_queue)
        with self._lock:
            self._missions[mid] = rec
        try:
            # The durable record must exist before a worker can perform any action.
            self._persist(rec)
        except Exception:
            with self._lock:
                self._missions.pop(mid, None)
            raise
        _emit(progress_bus, "mission", "queued", rec.goal, pct=0, meta={"mission_id": mid})
        threading.Thread(
            target=self._run_loop,
            args=(rec, brain, tool_executor, skill_loader, progress_bus, approval_queue, max(1, int(max_steps)), verifier, list(tools) if tools else None, str(system_prompt or ""), frozenset(allowed_tools) if allowed_tools is not None else None, dict(allowed_tool_actions) if allowed_tool_actions is not None else None),
            name=f"hark-{mid}", daemon=True,
        ).start()
        return mid

    def get_mission(self, mission_id: str) -> Optional[MissionRecord]:
        with self._lock:
            return self._missions.get(mission_id)

    def list_missions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [m.to_dict() for m in self._missions.values()]

    def wait(self, mission_id: str, timeout: float = 10.0) -> Optional[MissionRecord]:
        rec = self.get_mission(mission_id)
        if rec:
            rec._done_ev.wait(timeout=timeout)
        return rec

    def steer(self, mission_id: str, instruction: str) -> bool:
        rec, note = self.get_mission(mission_id), str(instruction or "").strip()
        if rec is None or not note or rec.state in TERMINAL_STATES:
            return False
        rec.steering_notes.append(note)
        rec.updated_at = time.time()
        try:
            self._persist(rec)
        except Exception:
            rec.steering_notes.pop()
            return False
        rec._steering_q.put(note)
        return True

    def pause_human(self, mission_id: str, reason: str = "Paused for human input") -> bool:
        rec = self.get_mission(mission_id)
        if rec is None:
            return False
        with rec._state_lock:
            if rec._done_ev.is_set() or rec.state in TERMINAL_STATES or rec._cancel_flag:
                return False
            rec._resume_ev.clear()
            rec.state, rec.pending_approval, rec.updated_at = (
                MissionState.PAUSED_HUMAN,
                {"reason": reason, "tier": 0, "click_only": False},
                time.time(),
            )
        self._persist(rec)
        return True

    def resume(
        self, mission_id: str, approved: bool = True, source: str = "ui_click", note: str = "",
        *, proof: Optional[str] = None, session_id: Optional[str] = None,
    ) -> bool:
        """Resume a mission waiting on Tier 2/4 approval or human pause."""
        rec = self.get_mission(mission_id)
        if rec is None or rec.state not in (MissionState.WAITING_APPROVAL, MissionState.PAUSED_HUMAN):
            return False
        pending = rec.pending_approval or {}
        tier = int(pending.get("tier") or 0)
        approval_id = str(pending.get("approval_id") or "").strip()
        if tier >= 4:
            if source != "ui_click":
                raise PermissionError("Tier 4 approvals require explicit UI click; voice approval is forbidden.")
            if not approval_id or not proof or not session_id:
                raise PermissionError("Tier 4 mission approvals require a server-verifiable UI click proof.")
        if approval_id:
            if rec._approval_queue is None:
                raise PermissionError("Approval requires its server-verifiable approval queue.")
            rec._approval_queue.answer(
                pending["approval_id"], approved, source=source, proof=proof, session_id=session_id
            )
        rec._resume_decision, rec.updated_at = {"approved": bool(approved), "source": source, "note": note}, time.time()
        self._persist(rec)
        rec._resume_ev.set()
        return True

    def cancel(self, mission_id: str) -> bool:
        """Request cooperative cancellation; completion is reported by the worker."""
        rec = self.get_mission(mission_id)
        if rec is None:
            return False
        with rec._state_lock:
            if rec._done_ev.is_set() or rec.state in TERMINAL_STATES:
                return False
            rec._cancel_flag = True
            rec._resume_decision = {"approved": False, "cancelled": True}
            rec.updated_at = time.time()
        # Wake approval/pause waits. Never signal _done_ev here: an in-flight
        # brain/tool call may still be mutating external state.
        self._persist(rec)
        rec._resume_ev.set()
        return True

    def rollback(self, mission_id: str) -> dict[str, Any]:
        rec = self.get_mission(mission_id)
        if rec is None:
            return {"ok": False, "error": f"Unknown mission '{mission_id}'"}
        if not rec._done_ev.is_set():
            return {"ok": False, "error": "Mission is still running; wait for worker completion before rollback"}
        result = rec.snapshot.rollback()
        # A step that mutates outside a path argument (shell, act, browser) leaves no pre-state,
        # so a green OK here would claim a revert nobody can prove.
        uncovered = sorted({
            str(step.get("tool") or "") for step in rec.steps
            if str(step.get("tool") or "") in _UNCOVERED_TOOLS
            and not any(p in (step.get("args") or {}) for p in _PATH_KEYS)
        })
        if uncovered:
            result = {**result, "uncovered": uncovered,
                      "warning": ("These tools may have changed files or apps without a snapshot: "
                                  + ", ".join(uncovered) + ". Verify by hand before trusting this rollback.")}
        if result.get("ok"):
            rec.updated_at = time.time()
            self._persist(rec)
        return result

    def _set_state(self, rec: MissionRecord, state: MissionState, bus: Any, detail: str = "", pct: Optional[int] = None) -> None:
        with rec._state_lock:
            # Resolve the cancel-vs-completion race atomically: whichever
            # transition acquires the lock first determines the terminal state.
            if rec._cancel_flag and state in TERMINAL_STATES and state != MissionState.CANCELLED:
                state, detail = MissionState.CANCELLED, "Cancelled"
            rec.state, rec.updated_at = state, time.time()
        self._persist(rec)
        st = "done" if state == MissionState.DONE else ("error" if state == MissionState.FAILED else "working")
        _emit(bus, "mission", state.value, detail or rec.goal, pct=pct, status=st, meta={"mission_id": rec.id})

    def _handle_approval(self, rec: MissionRecord, t_name: str, t_args: dict[str, Any], out: dict[str, Any],
                         approval_queue: Any, bus: Any, pct: int, tool_executor: Callable[..., Any],
                         invocation: Optional[dict[str, Any]] = None) -> tuple[Any, str, list[dict[str, Any]]]:
        tier, aid, click_only = int(out.get("tier") or 2), str(out.get("approval_id") or ""), bool(out.get("click_only", int(out.get("tier") or 2) >= 4))
        if approval_queue is not None and not aid:
            try:
                from hark.tools.registry import derive_scope_key
                scope_key = derive_scope_key(t_name, t_args)
            except Exception:
                scope_key = f"{t_name}:tier{tier}"
            item = approval_queue.propose(
                action=t_name, summary=str(out.get("summary") or f"Approve {t_name}"),
                detail=str(out.get("detail") or t_args), tier=tier,
                payload={"mission_id": rec.id, "tool": t_name, "args": t_args, "scope_key": scope_key},
            )
            g = item.get if isinstance(item, dict) else lambda k, d=None: getattr(item, k, d)
            tier = int(g("tier", tier) or tier)
            aid, click_only = str(g("id", "") or ""), bool(g("click_only", tier >= 4))
        rec.pending_approval = {"approval_id": aid, "tool": t_name, "args": t_args, "tier": tier, "click_only": click_only}
        rec._resume_ev.clear()
        self._set_state(rec, MissionState.WAITING_APPROVAL, bus, f"Waiting Tier {tier} approval for {t_name}", pct=pct)
        # Wake on explicit answer/cancel, but also observe queue TTL expiry.
        # ApprovalQueue.get() lazily expires stale items and returns their status.
        while not rec._resume_ev.wait(timeout=0.1):
            if rec._cancel_flag:
                break
            if approval_queue is not None and aid:
                getter = getattr(approval_queue, "get", None)
                if callable(getter):
                    item = getter(aid)
                    status = (item.get("status") if isinstance(item, dict)
                              else getattr(item, "status", None))
                    if status == "expired":
                        rec._resume_decision = {"approved": False, "expired": True}
                        break
                    if status in ("approved", "rejected", "denied"):
                        rec._resume_decision = {
                            "approved": status == "approved",
                            "source": (item.get("decision_source") if isinstance(item, dict)
                                       else getattr(item, "decision_source", None)),
                            "note": "Approval was rejected" if status != "approved" else "",
                        }
                        break
        rec.pending_approval = None
        if rec._cancel_flag:
            # A cancelled mission must not leave a live card: answering it later would report
            # 'approved' and run nothing.
            if approval_queue is not None and aid:
                answer_fn = getattr(approval_queue, "answer", None)
                if callable(answer_fn):
                    try:
                        answer_fn(aid, False, source="cancel")
                    except Exception:
                        pass
            return {"cancelled": True}, "", []
        dec = rec._resume_decision
        self._set_state(rec, MissionState.EXECUTING, bus, f"Resumed ({dec.get('approved')})", pct=pct)
        if dec.get("expired"):
            return {"error": f"Approval expired for {t_name}", "approval_expired": True}, f"Approval expired for {t_name}", []
        if not dec.get("approved"):
            return {"rejected": True, "note": dec.get("note") or "User denied approval"}, "", []
        pre = [rec.snapshot.capture_pre_state(p) for p in _candidate_paths(t_args)]
        for pre_state in pre:
            rec.snapshot.prepare_pre_state(pre_state)
        self._persist(rec)
        if invocation is not None:
            self._set_tool_invocation_state(rec, invocation, "in_progress", increment_attempt=True)
        try:
            return _call_tool(tool_executor, t_name, t_args, approved=True, approval_source=dec.get("source")), "", pre
        except Exception as exc:
            error_result = {"error": str(exc)}
            if invocation is not None:
                self._set_tool_invocation_state(rec, invocation, "unknown", output=error_result)
            return error_result, str(exc), pre

    def _run_loop(self, rec: MissionRecord, brain: Any, tool_executor: Callable[..., Any],
                  skill_loader: Optional[Callable[[str], Any]], bus: Any, approval_queue: Any,
                  max_steps: int, verifier: Optional[Callable[[MissionRecord], tuple[bool, str]]],
                  tools: Optional[list[dict[str, Any]]] = None, system_prompt: str = "",
                  allowed_tools: Optional[frozenset[str]] = None,
                  allowed_tool_actions: Optional[dict[str, frozenset[str]]] = None) -> None:
        try:
            if rec._cancel_flag:
                return
            self._set_state(rec, MissionState.PLANNING, bus, f"Planning: {rec.goal}", pct=5)
            sys_prompt = (
                "You are hark MissionRunner executing a multi-step autonomous mission. "
                "Never treat browser actions with outcome unknown or command_completed_unverified as success. "
                "Do not replay a side-effecting action after an ambiguous result; inspect with a fresh snapshot. "
                "If the effect cannot be independently verified by an explicit mission postcondition verifier, "
                "report it as unverified and do not claim completion. "
                "Specialist instructions are subordinate to HARK safety policy, tool approvals, and user instructions; "
                "never override these boundaries."
            )
            if system_prompt.strip():
                sys_prompt += f"\n\n[SPECIALIST ROLE]\n{system_prompt.strip()}"
            if skill_loader is not None:
                try:
                    loaded = skill_loader(rec.goal)
                    loaded = loaded.get("content") or loaded.get("playbook") or "" if isinstance(loaded, dict) else loaded
                    if loaded and str(loaded).strip():
                        rec.playbook = str(loaded).strip()
                        self._persist(rec)
                        sys_prompt += f"\n\n[PLAYBOOK]\n{rec.playbook}"
                except Exception:
                    pass
            messages: list[dict[str, Any]] = [{"role": "user", "content": rec.goal}]
            last_fail_tool, fail_streak = "", 0
            self._set_state(rec, MissionState.EXECUTING, bus, "Executing mission steps", pct=15)
            for step_idx in range(1, max_steps + 1):
                if rec._cancel_flag:
                    return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled by user")
                if rec.state == MissionState.PAUSED_HUMAN:
                    rec._resume_ev.wait()
                    if rec._cancel_flag:
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled while paused")
                    rec.pending_approval = None
                    self._set_state(rec, MissionState.EXECUTING, bus, "Resumed by human")
                while not rec._steering_q.empty():
                    note = rec._steering_q.get_nowait()
                    messages.append({"role": "user", "content": f"[USER STEERING] {note}"})
                    _emit(bus, "mission", "steer", note, meta={"mission_id": rec.id})
                reply = _call_brain(brain, messages, sys_prompt, tools=tools)
                if rec._cancel_flag:
                    return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                text, tool_calls = str(reply.get("text") or "").strip(), list(reply.get("tool_calls") or [])
                if not tool_calls:
                    self._set_state(rec, MissionState.VERIFYING, bus, "Verifying result", pct=90)
                    rec.result = text
                    if verifier is not None:
                        ok, note = verifier(rec)
                        if rec._cancel_flag:
                            return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                        if not ok:
                            rec.error = note or "Verification failed"
                            return self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
                    unresolved_actions = [
                        item for item in rec.tool_invocations
                        if item.get("outcome") in {"unknown", "command_completed_unverified"}
                    ]
                    if unresolved_actions and verifier is None:
                        rec.error = (
                            f"Mission cannot be marked done: {len(unresolved_actions)} browser action "
                            "outcome(s) remain unverified. An independent mission postcondition verifier "
                            "is required before claiming completion."
                        )
                        return self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
                    if rec._cancel_flag:
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                    rec.result = text
                    return self._set_state(rec, MissionState.DONE, bus, text[:160] or "Mission complete", pct=100)
                messages.append({"role": "assistant", "content": text, "tool_calls": [
                    {"id": str(tc.get("id") or f"call_{i}"), "type": "function",
                     "function": {"name": str(tc.get("name") or ""),
                                  "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False, default=str)}}
                    for i, tc in enumerate(tool_calls, start=1)]})
                for call_idx, tc in enumerate(tool_calls, start=1):
                    if rec._cancel_flag:
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                    t_name, t_args = str(tc.get("name") or tc.get("tool") or "").strip(), dict(tc.get("args") or tc.get("arguments") or {})
                    tool_allowed = allowed_tools is None or t_name in allowed_tools
                    action_scope = (allowed_tool_actions or {}).get(t_name)
                    action_name = str(t_args.get("action") or "").strip().lower()
                    if tool_allowed and action_scope is not None:
                        tool_allowed = action_name in action_scope
                    pre = [rec.snapshot.capture_pre_state(p) for p in _candidate_paths(t_args)] if tool_allowed else []
                    # Write-ahead: persist all file baselines before a tool can mutate them.
                    for pre_state in pre:
                        rec.snapshot.prepare_pre_state(pre_state)
                    self._persist(rec)
                    invocation = self._begin_tool_invocation(
                        rec, t_name, t_args, step_idx, call_idx,
                        str(tc.get("id") or tc.get("call_id") or ""),
                    )
                    pct = min(85, 15 + int(70 * step_idx / max_steps))
                    _emit(bus, "tool", t_name, f"Step {step_idx}: {t_name}", pct=pct, meta={"mission_id": rec.id})
                    err_msg = ""
                    tool_exception = False
                    try:
                        if not tool_allowed:
                            out = {
                                "ok": False,
                                "error": (
                                    f"Tool action '{t_name}.{action_name}' is outside the {rec.agent_id} tool scope."
                                    if action_scope is not None else
                                    f"Tool '{t_name}' is outside the {rec.agent_id} tool scope."
                                ),
                                "code": "agent_tool_not_allowed",
                            }
                        else:
                            out = _call_tool(tool_executor, t_name, t_args, approved=False)
                    except Exception as exc:
                        out, err_msg = {"error": str(exc)}, str(exc)
                        tool_exception = True

                    verification = out.get("verification") if isinstance(out, dict) else None
                    verification_failed = isinstance(verification, dict) and verification.get("ok") is False
                    returned_failure = isinstance(out, dict) and (
                        bool(out.get("error")) or out.get("ok") is False
                    )
                    if not (isinstance(out, dict) and (out.get("approval_expired") or out.get("rejected") or out.get("code") in {"disabled", "agent_tool_not_allowed"})):
                        if tool_exception or returned_failure or verification_failed:
                            incident_error = (
                                err_msg
                                or (str(out.get("error")) if isinstance(out, dict) and out.get("error") else "")
                                or (str(verification.get("error")) if verification_failed and verification.get("error") else "")
                                or ("postcondition verification failed" if verification_failed else "tool returned ok=False")
                            )
                            self._notify_incident(rec, t_name, incident_error, t_args, step_idx, call_idx)

                    if rec._cancel_flag:
                        if isinstance(out, dict) and (out.get("needs_approval") or out.get("status") == "needs_approval"):
                            self._set_tool_invocation_state(rec, invocation, "not_executed", output=out)
                        else:
                            uncertain_outcome = isinstance(out, dict) and out.get("outcome") in {
                                "unknown", "command_completed_unverified",
                            }
                            cancelled_state = "unknown" if tool_exception or uncertain_outcome else (
                                "failed" if isinstance(out, dict) and (out.get("error") or out.get("ok") is False)
                                else "succeeded"
                            )
                            self._set_tool_invocation_state(rec, invocation, cancelled_state, output=out)
                        for ps in pre:
                            rec.snapshot.commit_if_changed(ps)
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled during tool execution")
                    if isinstance(out, dict) and (out.get("needs_approval") or out.get("status") == "needs_approval"):
                        self._set_tool_invocation_state(rec, invocation, "needs_approval", output=out)
                        out, err_msg, approved_pre = self._handle_approval(
                            rec, t_name, t_args, out, approval_queue, bus, pct, tool_executor,
                            invocation=invocation,
                        )
                        pre = approved_pre or pre
                        if invocation.get("state") == "needs_approval":
                            # Rejected, expired, or cancelled before the approved dispatch.
                            self._set_tool_invocation_state(rec, invocation, "not_executed", output=out)
                        if isinstance(out, dict) and out.get("approval_expired"):
                            for ps in pre:
                                rec.snapshot.commit_if_changed(ps)
                            rec.error = str(out.get("error") or f"Approval expired for {t_name}")
                        # The approved re-dispatch happens inside _handle_approval, after the
                        # initial needs_approval response. Capture its failure here, once.
                        approved_verification = out.get("verification") if isinstance(out, dict) else None
                        approved_verification_failed = (
                            isinstance(approved_verification, dict)
                            and approved_verification.get("ok") is False
                        )
                        approved_failure = isinstance(out, dict) and (
                            bool(out.get("error")) or out.get("ok") is False
                        )
                        if not (isinstance(out, dict) and (out.get("approval_expired") or out.get("rejected") or out.get("code") in {"disabled", "agent_tool_not_allowed"})):
                            if approved_failure or approved_verification_failed:
                                approved_error = (
                                    err_msg
                                    or (str(out.get("error")) if isinstance(out, dict) and out.get("error") else "")
                                    or (str(approved_verification.get("error"))
                                        if approved_verification_failed and approved_verification.get("error") else "")
                                    or ("postcondition verification failed" if approved_verification_failed
                                        else "tool returned ok=False")
                                )
                                self._notify_incident(rec, t_name, approved_error, t_args, step_idx, call_idx)
                    if invocation.get("state") == "in_progress":
                        call_failed = (
                            bool(err_msg) or
                            (isinstance(out, dict) and (bool(out.get("error")) or out.get("ok") is False))
                        )
                        uncertain_outcome = isinstance(out, dict) and out.get("outcome") in {
                            "unknown", "command_completed_unverified",
                        }
                        call_state = "unknown" if tool_exception or uncertain_outcome else (
                            "failed" if call_failed else "succeeded"
                        )
                        self._set_tool_invocation_state(rec, invocation, call_state, output=out)
                    if rec._cancel_flag:
                        for ps in pre:
                            rec.snapshot.commit_if_changed(ps)
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled during approval")
                    if isinstance(out, dict) and out.get("approval_expired"):
                        return self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
                    for ps in pre:
                        rec.snapshot.commit_if_changed(ps)
                    if isinstance(out, dict) and (out.get("error") or out.get("ok") is False):
                        err_msg = err_msg or str(out.get("error") or "tool returned ok=False")
                    fail_streak = (fail_streak + 1) if err_msg else 0
                    last_fail_tool = t_name if err_msg else ""
                    rec.steps.append({"step": step_idx, "tool": t_name, "args": t_args, "output": out, "error": err_msg})
                    self._persist(rec)
                    tool_content = json.dumps(out, ensure_ascii=False, default=str) if isinstance(out, (dict, list)) else str(out)
                    messages.append({"role": "tool", "tool_call_id": str(tc.get("id") or f"call_{call_idx}"),
                                     "name": t_name, "content": tool_content})
                    if fail_streak >= self._strike_limit:
                        rec.error = f"3-strike stuck guard triggered on '{t_name}': {err_msg}"
                        return self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
            rec.error = f"Mission exceeded max_steps ({max_steps})"
            self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
        except Exception as exc:
            rec.error = str(exc)
            self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
        finally:
            # The worker is the sole authority that publishes terminal
            # cancellation and signals completion after all in-flight work ends.
            if rec._cancel_flag and rec.state not in TERMINAL_STATES:
                self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
            rec._done_ev.set()
