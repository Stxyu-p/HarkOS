"""Autonomous Long-Running Mission Runner for hark v3.

Background daemon-thread mission loop (<300ms return) with Playbook injection,
mid-flight steering, Tier 2/4 approval pause/resume, 3-strike guard, and
1-click multi-file rollback (MissionSnapshot).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib, os, queue, shutil, threading, time, uuid
from pathlib import Path
from typing import Any, Callable, Optional

from hark_paths import resolve_user_paths


class MissionState(str, Enum):
    QUEUED, PLANNING, EXECUTING = "queued", "planning", "executing"
    WAITING_APPROVAL, PAUSED_HUMAN, VERIFYING = "waiting_approval", "paused_human", "verifying"
    DONE, FAILED, CANCELLED = "done", "failed", "cancelled"


TERMINAL_STATES = frozenset({MissionState.DONE, MissionState.FAILED, MissionState.CANCELLED})
_PATH_KEYS = ("path", "file_path", "target_file", "filename", "filepath")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _default_snapshot_root() -> Path:
    """Keep mission rollback snapshots inside the active HARK user-data root."""
    return resolve_user_paths().root / "snapshots"


class MissionSnapshot:
    """Records pre-edit backups of every file modified or created during a mission."""

    def __init__(self, mission_id: str, snapshot_root: Optional[Path] = None) -> None:
        self.mission_id = mission_id
        self.dir = (Path(snapshot_root) if snapshot_root else _default_snapshot_root()) / mission_id
        self._lock, self._entries = threading.Lock(), {}

    def capture_pre_state(self, path: Path | str) -> dict[str, Any]:
        p = Path(path).resolve()
        if p.is_file():
            raw = p.read_bytes()
            return {"path": str(p), "existed": True, "bytes": raw, "sha256": _sha256(raw)}
        return {"path": str(p), "existed": False, "bytes": None, "sha256": ""}

    def record_file(self, path: Path | str, pre_state: Optional[dict[str, Any]] = None) -> None:
        p, key = Path(path).resolve(), str(Path(path).resolve())
        with self._lock:
            if key in self._entries:
                return
            st = pre_state or self.capture_pre_state(p)
            bak_path: Optional[str] = None
            if st["existed"] and st["bytes"] is not None:
                self.dir.mkdir(parents=True, exist_ok=True)
                bak = self.dir / f"{len(self._entries):03d}_{p.name}.bak"
                bak.write_bytes(st["bytes"])
                bak_path = str(bak)
            self._entries[key] = {"path": key, "existed": bool(st["existed"]), "backup_path": bak_path, "sha256": st.get("sha256", "")}

    def commit_if_changed(self, pre_state: dict[str, Any]) -> bool:
        p = Path(pre_state["path"])
        now_exists = p.is_file()
        changed = (pre_state["existed"] != now_exists) or (now_exists and _sha256(p.read_bytes()) != pre_state["sha256"])
        if changed:
            self.record_file(p, pre_state=pre_state)
        return changed

    @property
    def files_touched(self) -> list[str]:
        with self._lock:
            return list(self._entries.keys())

    def rollback(self) -> dict[str, Any]:
        """Atomically revert every file modified or created during the mission."""
        reverted, deleted, errors = [], [], []
        with self._lock:
            items = list(self._entries.values())
        for item in reversed(items):
            target = Path(item["path"])
            try:
                if item["existed"] and item["backup_path"]:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:6]}.rollback")
                    shutil.copy2(item["backup_path"], tmp)
                    os.replace(tmp, target)
                    reverted.append(str(target))
                elif not item["existed"] and target.exists():
                    target.unlink()
                    deleted.append(str(target))
            except OSError as exc:
                errors.append(f"{target}: {exc}")
        return {"ok": not errors, "reverted": reverted, "deleted": deleted, "errors": errors}


@dataclass
class MissionRecord:
    id: str
    goal: str
    state: MissionState = MissionState.QUEUED
    steps: list[dict[str, Any]] = field(default_factory=list)
    result: str = ""
    error: str = ""
    playbook: str = ""
    pending_approval: Optional[dict[str, Any]] = None
    steering_notes: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    snapshot: MissionSnapshot = field(default_factory=lambda: MissionSnapshot("unset"))
    _steering_q: queue.Queue = field(default_factory=queue.Queue, repr=False)
    _resume_ev: threading.Event = field(default_factory=threading.Event, repr=False)
    _done_ev: threading.Event = field(default_factory=threading.Event, repr=False)
    _resume_decision: dict[str, Any] = field(default_factory=dict, repr=False)
    _cancel_flag: bool = field(default=False, repr=False)
    _approval_queue: Any = field(default=None, repr=False)
    _state_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "goal": self.goal, "state": self.state.value, "steps": list(self.steps),
                "result": self.result, "error": self.error, "playbook_loaded": bool(self.playbook),
                "pending_approval": self.pending_approval, "files_touched": self.snapshot.files_touched,
                "steering_notes": list(self.steering_notes), "cancel_requested": self._cancel_flag,
                "created_at": self.created_at, "updated_at": self.updated_at}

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

def _call_brain(brain: Any, messages: list[dict[str, Any]], system: str) -> dict[str, Any]:
    resp = brain.chat(messages, system=system) if hasattr(brain, "chat") and callable(brain.chat) else brain(messages, system=system)
    return resp if isinstance(resp, dict) else {"text": str(resp or ""), "tool_calls": []}

def _call_tool(executor: Callable[..., Any], name: str, args: dict[str, Any], approved: bool = False) -> Any:
    if not approved:
        return executor(name, args)
    try:
        return executor(name, args, approved=True)
    except TypeError:
        return executor(name, {**args, "_approved": True})


class MissionRunner:
    """Thread-safe autonomous mission orchestrator with rollback & approval pause."""

    def __init__(self, snapshot_root: Optional[Path] = None, strike_limit: int = 3) -> None:
        self._snapshot_root, self._strike_limit = snapshot_root, max(2, int(strike_limit))
        self._lock, self._missions = threading.Lock(), {}

    def start_mission(
        self, goal: str, brain: Any, tool_executor: Callable[..., Any],
        skill_loader: Optional[Callable[[str], Any]] = None, progress_bus: Any = None,
        approval_queue: Any = None, max_steps: int = 20,
        verifier: Optional[Callable[[MissionRecord], tuple[bool, str]]] = None,
    ) -> str:
        """Start mission in background daemon thread; returns mission_id immediately (<300ms)."""
        mid = f"mission-{uuid.uuid4().hex[:10]}"
        rec = MissionRecord(id=mid, goal=str(goal or "").strip(), snapshot=MissionSnapshot(mid, self._snapshot_root), _approval_queue=approval_queue)
        with self._lock:
            self._missions[mid] = rec
        _emit(progress_bus, "mission", "queued", rec.goal, pct=0, meta={"mission_id": mid})
        threading.Thread(
            target=self._run_loop,
            args=(rec, brain, tool_executor, skill_loader, progress_bus, approval_queue, max(1, int(max_steps)), verifier),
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
        rec._steering_q.put(note)
        rec.updated_at = time.time()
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
        return True

    def resume(self, mission_id: str, approved: bool = True, source: str = "ui_click", note: str = "") -> bool:
        """Resume a mission waiting on Tier 2/4 approval or human pause."""
        rec = self.get_mission(mission_id)
        if rec is None or rec.state not in (MissionState.WAITING_APPROVAL, MissionState.PAUSED_HUMAN):
            return False
        pending = rec.pending_approval or {}
        if int(pending.get("tier") or 0) >= 4 and source != "ui_click":
            raise PermissionError("Tier 4 approvals require explicit UI click; voice approval is forbidden.")
        if rec._approval_queue is not None and pending.get("approval_id"):
            rec._approval_queue.answer(pending["approval_id"], approved, source=source)
        rec._resume_decision, rec.updated_at = {"approved": bool(approved), "source": source, "note": note}, time.time()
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
        rec._resume_ev.set()
        return True

    def rollback(self, mission_id: str) -> dict[str, Any]:
        rec = self.get_mission(mission_id)
        if rec is None:
            return {"ok": False, "error": f"Unknown mission '{mission_id}'"}
        if not rec._done_ev.is_set():
            return {"ok": False, "error": "Mission is still running; wait for worker completion before rollback"}
        return rec.snapshot.rollback()

    def _set_state(self, rec: MissionRecord, state: MissionState, bus: Any, detail: str = "", pct: Optional[int] = None) -> None:
        with rec._state_lock:
            # Resolve the cancel-vs-completion race atomically: whichever
            # transition acquires the lock first determines the terminal state.
            if rec._cancel_flag and state in TERMINAL_STATES and state != MissionState.CANCELLED:
                state, detail = MissionState.CANCELLED, "Cancelled"
            rec.state, rec.updated_at = state, time.time()
        st = "done" if state == MissionState.DONE else ("error" if state == MissionState.FAILED else "working")
        _emit(bus, "mission", state.value, detail or rec.goal, pct=pct, status=st, meta={"mission_id": rec.id})

    def _handle_approval(self, rec: MissionRecord, t_name: str, t_args: dict[str, Any], out: dict[str, Any],
                         approval_queue: Any, bus: Any, pct: int, tool_executor: Callable[..., Any]) -> tuple[Any, str, list[dict[str, Any]]]:
        tier, aid, click_only = int(out.get("tier") or 2), str(out.get("approval_id") or ""), bool(out.get("click_only", int(out.get("tier") or 2) >= 4))
        if approval_queue is not None and not aid:
            item = approval_queue.propose(
                action=t_name, summary=str(out.get("summary") or f"Approve {t_name}"),
                detail=str(out.get("detail") or t_args), tier=tier,
                payload={"mission_id": rec.id, "tool": t_name, "args": t_args},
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
            return {"cancelled": True}, "", []
        dec = rec._resume_decision
        self._set_state(rec, MissionState.EXECUTING, bus, f"Resumed ({dec.get('approved')})", pct=pct)
        if dec.get("expired"):
            return {"error": f"Approval expired for {t_name}", "approval_expired": True}, f"Approval expired for {t_name}", []
        if not dec.get("approved"):
            return {"rejected": True, "note": dec.get("note") or "User denied approval"}, "", []
        pre = [rec.snapshot.capture_pre_state(p) for p in _candidate_paths(t_args)]
        try:
            return _call_tool(tool_executor, t_name, t_args, approved=True), "", pre
        except Exception as exc:
            return {"error": str(exc)}, str(exc), pre

    def _run_loop(self, rec: MissionRecord, brain: Any, tool_executor: Callable[..., Any],
                  skill_loader: Optional[Callable[[str], Any]], bus: Any, approval_queue: Any,
                  max_steps: int, verifier: Optional[Callable[[MissionRecord], tuple[bool, str]]]) -> None:
        try:
            if rec._cancel_flag:
                return
            self._set_state(rec, MissionState.PLANNING, bus, f"Planning: {rec.goal}", pct=5)
            sys_prompt = "You are hark MissionRunner executing a multi-step autonomous mission."
            if skill_loader is not None:
                try:
                    loaded = skill_loader(rec.goal)
                    loaded = loaded.get("content") or loaded.get("playbook") or "" if isinstance(loaded, dict) else loaded
                    if loaded and str(loaded).strip():
                        rec.playbook = str(loaded).strip()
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
                reply = _call_brain(brain, messages, sys_prompt)
                if rec._cancel_flag:
                    return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                text, tool_calls = str(reply.get("text") or "").strip(), list(reply.get("tool_calls") or [])
                if not tool_calls:
                    self._set_state(rec, MissionState.VERIFYING, bus, "Verifying result", pct=90)
                    if verifier is not None:
                        ok, note = verifier(rec)
                        if rec._cancel_flag:
                            return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                        if not ok:
                            rec.error = note or "Verification failed"
                            return self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
                    if rec._cancel_flag:
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                    rec.result = text
                    return self._set_state(rec, MissionState.DONE, bus, text[:160] or "Mission complete", pct=100)
                messages.append({"role": "assistant", "content": text, "tool_calls": tool_calls})
                for tc in tool_calls:
                    if rec._cancel_flag:
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled")
                    t_name, t_args = str(tc.get("name") or tc.get("tool") or "").strip(), dict(tc.get("args") or tc.get("arguments") or {})
                    pre = [rec.snapshot.capture_pre_state(p) for p in _candidate_paths(t_args)]
                    pct = min(85, 15 + int(70 * step_idx / max_steps))
                    _emit(bus, "tool", t_name, f"Step {step_idx}: {t_name}", pct=pct, meta={"mission_id": rec.id})
                    err_msg = ""
                    try:
                        out = _call_tool(tool_executor, t_name, t_args, approved=False)
                    except Exception as exc:
                        out, err_msg = {"error": str(exc)}, str(exc)
                    if rec._cancel_flag:
                        for ps in pre:
                            rec.snapshot.commit_if_changed(ps)
                        return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled during tool execution")
                    if isinstance(out, dict) and (out.get("needs_approval") or out.get("status") == "needs_approval"):
                        out, err_msg, pre = self._handle_approval(rec, t_name, t_args, out, approval_queue, bus, pct, tool_executor)
                        if rec._cancel_flag:
                            for ps in pre:
                                rec.snapshot.commit_if_changed(ps)
                            return self._set_state(rec, MissionState.CANCELLED, bus, "Cancelled during approval")
                        if isinstance(out, dict) and out.get("approval_expired"):
                            rec.error = str(out.get("error") or f"Approval expired for {t_name}")
                            return self._set_state(rec, MissionState.FAILED, bus, rec.error, pct=100)
                    for ps in pre:
                        rec.snapshot.commit_if_changed(ps)
                    if isinstance(out, dict) and (out.get("error") or out.get("ok") is False):
                        err_msg = err_msg or str(out.get("error") or "tool returned ok=False")
                    fail_streak = ((fail_streak + 1) if t_name == last_fail_tool else 1) if err_msg else 0
                    last_fail_tool = t_name if err_msg else ""
                    rec.steps.append({"step": step_idx, "tool": t_name, "args": t_args, "output": out, "error": err_msg})
                    messages.append({"role": "tool", "name": t_name, "content": str(out)})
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
