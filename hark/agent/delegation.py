"""Immutable, least-privilege contracts for bounded specialist child tasks.

This module defines the delegation wire contract only. It does not launch workers,
create runtimes, grant approvals, or treat a child's completion as parent acceptance.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Mapping

from .specialists import get_agent


READ_ONLY_CHILD_AGENTS = frozenset({
    "researcher", "architect", "tester", "security", "reviewer", "verifier",
})
MAX_CHILD_STEPS = 8
MAX_CHILD_TIMEOUT_SECONDS = 300
MAX_CHILD_TASKS_PER_PARENT = 16
MAX_CHILD_RESULT_CHARS = 12_000
MAX_ARTIFACT_REFS = 10


def _bounded_integer(name: str, value: object, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    return value


class TaskStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


class TaskDecision(str, Enum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


def _normalized_text_tuple(name: str, values: Iterable[str], *, max_items: int, max_chars: int) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{name} must be a collection of text values")
    normalized = tuple(str(value).strip() for value in values)
    if (
        len(normalized) > max_items
        or any(not value or len(value) > max_chars for value in normalized)
        or len(set(normalized)) != len(normalized)
    ):
        raise ValueError(f"{name} must contain unique, non-empty text values within its limits")
    return normalized


@dataclass(frozen=True)
class TaskContract:
    """Frozen child-task request; its scope can only narrow the selected profile."""

    task_id: str
    parent_mission_id: str
    agent_id: str
    objective: str
    allowed_tools: tuple[str, ...]
    allowed_tool_actions: tuple[tuple[str, tuple[str, ...]], ...] = ()
    max_steps: int = 5
    timeout_seconds: int = 60
    max_result_chars: int = 4_000
    depth: int = 1
    contract_version: int = 1
    acceptance_criteria: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        task_id = str(self.task_id or "").strip()
        parent_id = str(self.parent_mission_id or "").strip()
        objective = str(self.objective or "").strip()
        agent_id = str(self.agent_id or "").strip().casefold()
        if not task_id or len(task_id) > 128:
            raise ValueError("task ID must be non-empty and at most 128 characters")
        if not parent_id or len(parent_id) > 128:
            raise ValueError("parent mission ID must be non-empty and at most 128 characters")
        if not objective or len(objective) > 1_000:
            raise ValueError("objective must be non-empty and at most 1000 characters")
        if isinstance(self.contract_version, bool) or self.contract_version != 1:
            raise ValueError("unsupported task contract version")
        if agent_id not in READ_ONLY_CHILD_AGENTS:
            raise ValueError("only a read-only specialist may be delegated in Phase 2")
        profile = get_agent(agent_id)
        if profile is None or profile.allowed_tools is None:
            raise ValueError("child specialist must have a bounded tool allowlist")

        if isinstance(self.allowed_tools, (str, bytes)):
            raise ValueError("allowed_tools must be a collection of tool names")
        tools = tuple(sorted({str(tool).strip() for tool in self.allowed_tools if str(tool).strip()}))
        if not tools:
            raise ValueError("child contract must allow at least one tool")
        if not set(tools) <= set(profile.allowed_tools):
            raise ValueError("child tool scope exceeds the specialist profile")

        profile_actions = dict(profile.allowed_tool_actions)
        supplied_actions: dict[str, tuple[str, ...]] = {}
        for tool, actions in self.allowed_tool_actions:
            tool_name = str(tool).strip()
            if isinstance(actions, (str, bytes)):
                raise ValueError("child tool actions must be a collection of action names")
            normalized = tuple(sorted({str(action).strip().lower() for action in actions if str(action).strip()}))
            if tool_name in supplied_actions or tool_name not in tools or not normalized:
                raise ValueError("child tool action scope is invalid")
            permitted = profile_actions.get(tool_name)
            if permitted is None or not set(normalized) <= set(permitted):
                raise ValueError("child action scope exceeds the specialist profile")
            supplied_actions[tool_name] = normalized

        # Always materialize profile-level action restrictions. An omitted action row
        # must never turn a restricted tool (such as files) into an unrestricted one.
        action_rows: list[tuple[str, tuple[str, ...]]] = []
        for tool_name, permitted in profile_actions.items():
            if tool_name not in tools:
                continue
            effective = supplied_actions.get(tool_name, tuple(sorted(permitted)))
            if not effective or not set(effective) <= set(permitted):
                raise ValueError("child action scope exceeds the specialist profile")
            action_rows.append((tool_name, tuple(sorted(effective))))

        max_steps = _bounded_integer("max_steps", self.max_steps, 1, MAX_CHILD_STEPS)
        timeout_seconds = _bounded_integer(
            "timeout_seconds", self.timeout_seconds, 1, MAX_CHILD_TIMEOUT_SECONDS
        )
        max_result_chars = _bounded_integer(
            "max_result_chars", self.max_result_chars, 1, MAX_CHILD_RESULT_CHARS
        )
        if isinstance(self.depth, bool) or not isinstance(self.depth, int) or self.depth != 1:
            raise ValueError("child delegation depth must be exactly 1")
        acceptance_criteria = _normalized_text_tuple(
            "acceptance_criteria", self.acceptance_criteria, max_items=10, max_chars=300
        )

        object.__setattr__(self, "task_id", task_id)
        object.__setattr__(self, "parent_mission_id", parent_id)
        object.__setattr__(self, "agent_id", agent_id)
        object.__setattr__(self, "objective", objective)
        object.__setattr__(self, "allowed_tools", tools)
        object.__setattr__(self, "allowed_tool_actions", tuple(sorted(action_rows)))
        object.__setattr__(self, "max_steps", max_steps)
        object.__setattr__(self, "timeout_seconds", timeout_seconds)
        object.__setattr__(self, "max_result_chars", max_result_chars)
        object.__setattr__(self, "acceptance_criteria", acceptance_criteria)

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "parent_mission_id": self.parent_mission_id,
            "agent_id": self.agent_id,
            "objective": self.objective,
            "allowed_tools": list(self.allowed_tools),
            "allowed_tool_actions": {
                tool: list(actions) for tool, actions in self.allowed_tool_actions
            },
            "max_steps": self.max_steps,
            "timeout_seconds": self.timeout_seconds,
            "max_result_chars": self.max_result_chars,
            "depth": self.depth,
            "contract_version": self.contract_version,
            "acceptance_criteria": list(self.acceptance_criteria),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> "TaskContract":
        if not isinstance(payload, Mapping):
            raise ValueError("task contract payload must be a mapping")
        raw_actions = payload.get("allowed_tool_actions", {})
        if not isinstance(raw_actions, Mapping):
            raise ValueError("task contract action scope must be a mapping")
        return cls(
            task_id=str(payload.get("task_id") or ""),
            parent_mission_id=str(payload.get("parent_mission_id") or ""),
            agent_id=str(payload.get("agent_id") or ""),
            objective=str(payload.get("objective") or ""),
            allowed_tools=tuple(payload.get("allowed_tools") or ()),
            allowed_tool_actions=tuple(
                (str(tool), tuple(actions or ()))
                for tool, actions in raw_actions.items()
            ),
            max_steps=payload.get("max_steps", 5),
            timeout_seconds=payload.get("timeout_seconds", 60),
            max_result_chars=payload.get("max_result_chars", 4_000),
            depth=payload.get("depth", 1),
            contract_version=payload.get("contract_version", 1),
            acceptance_criteria=tuple(payload.get("acceptance_criteria") or ()),
        )


@dataclass(frozen=True)
class TaskResult:
    """Bounded, untrusted child output; acceptance belongs to the parent."""

    task_id: str
    agent_id: str
    status: TaskStatus
    summary: str
    artifact_refs: tuple[str, ...] = ()
    child_mission_id: str = ""

    def __post_init__(self) -> None:
        if not str(self.task_id or "").strip() or len(str(self.task_id)) > 128:
            raise ValueError("result task ID must be non-empty and at most 128 characters")
        if not str(self.agent_id or "").strip() or len(str(self.agent_id)) > 64:
            raise ValueError("result agent ID must be non-empty and at most 64 characters")
        if not isinstance(self.status, TaskStatus):
            try:
                object.__setattr__(self, "status", TaskStatus(str(self.status)))
            except ValueError as exc:
                raise ValueError("result status is not recognized") from exc
        if not isinstance(self.summary, str):
            raise ValueError("result summary must be text")
        child_mission_id = str(self.child_mission_id or "").strip()
        if child_mission_id and len(child_mission_id) > 128:
            raise ValueError("result child mission ID must be at most 128 characters")
        refs = tuple(str(ref).strip() for ref in self.artifact_refs)
        if len(refs) > MAX_ARTIFACT_REFS or any(not ref or len(ref) > 128 for ref in refs):
            raise ValueError(f"artifact references must be non-empty and limited to {MAX_ARTIFACT_REFS}")
        if len(set(refs)) != len(refs):
            raise ValueError("artifact references must be unique")
        object.__setattr__(self, "task_id", str(self.task_id).strip())
        object.__setattr__(self, "agent_id", str(self.agent_id).strip().casefold())
        object.__setattr__(self, "artifact_refs", refs)
        object.__setattr__(self, "child_mission_id", child_mission_id)


@dataclass(frozen=True)
class TaskAcceptance:
    """Durable parent decision about one child result."""

    parent_mission_id: str
    task_id: str
    child_mission_id: str
    decision: TaskDecision
    result_status: TaskStatus
    note: str
    result_digest: str
    criteria_met: tuple[str, ...] = ()
    reviewed_at: float = 0.0

    def __post_init__(self) -> None:
        parent_id = str(self.parent_mission_id or "").strip()
        task_id = str(self.task_id or "").strip()
        child_id = str(self.child_mission_id or "").strip()
        note = str(self.note or "").strip()
        if (
            not parent_id or len(parent_id) > 128
            or not task_id or len(task_id) > 128
            or not child_id or len(child_id) > 128
        ):
            raise ValueError("acceptance parent, task, and child mission IDs must be non-empty and at most 128 characters")
        if not note or len(note) > 1_000:
            raise ValueError("acceptance note must be non-empty and at most 1000 characters")
        decision = self.decision if isinstance(self.decision, TaskDecision) else TaskDecision(str(self.decision))
        result_status = (
            self.result_status if isinstance(self.result_status, TaskStatus)
            else TaskStatus(str(self.result_status))
        )
        criteria = _normalized_text_tuple(
            "criteria_met", self.criteria_met, max_items=10, max_chars=300
        )
        if decision == TaskDecision.REJECTED and criteria:
            raise ValueError("rejected results cannot mark acceptance criteria as met")
        digest = str(self.result_digest or "").strip().lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("acceptance result digest must be a SHA-256 hex digest")
        if isinstance(self.reviewed_at, bool) or not isinstance(self.reviewed_at, (int, float)) or self.reviewed_at <= 0:
            raise ValueError("acceptance reviewed_at must be a positive timestamp")
        object.__setattr__(self, "parent_mission_id", parent_id)
        object.__setattr__(self, "task_id", task_id)
        object.__setattr__(self, "child_mission_id", child_id)
        object.__setattr__(self, "decision", decision)
        object.__setattr__(self, "result_status", result_status)
        object.__setattr__(self, "note", note)
        object.__setattr__(self, "result_digest", digest)
        object.__setattr__(self, "criteria_met", criteria)
        object.__setattr__(self, "reviewed_at", float(self.reviewed_at))

    def to_dict(self) -> dict[str, object]:
        return {
            "parent_mission_id": self.parent_mission_id,
            "task_id": self.task_id,
            "child_mission_id": self.child_mission_id,
            "decision": self.decision.value,
            "result_status": self.result_status.value,
            "note": self.note,
            "result_digest": self.result_digest,
            "criteria_met": list(self.criteria_met),
            "reviewed_at": self.reviewed_at,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> "TaskAcceptance":
        return cls(
            parent_mission_id=str(payload.get("parent_mission_id") or ""),
            task_id=str(payload.get("task_id") or ""),
            child_mission_id=str(payload.get("child_mission_id") or ""),
            decision=TaskDecision(str(payload.get("decision") or "")),
            result_status=TaskStatus(str(payload.get("result_status") or "")),
            note=str(payload.get("note") or ""),
            result_digest=str(payload.get("result_digest") or ""),
            criteria_met=tuple(payload.get("criteria_met") or ()),
            reviewed_at=payload.get("reviewed_at", 0.0),
        )


def build_task_contract(
    *,
    task_id: str,
    parent_mission_id: str,
    agent_id: str,
    objective: str,
    parent_allowed_tools: Iterable[str] | None = None,
    parent_allowed_tool_actions: Mapping[str, Iterable[str]] | None = None,
    max_steps: int = 5,
    timeout_seconds: int = 60,
    max_result_chars: int = 4_000,
    depth: int = 1,
    acceptance_criteria: Iterable[str] = (),
) -> TaskContract:
    """Build a child contract by intersecting parent authority with profile scope.

    A missing parent tool allowlist means the parent is using HARK's existing
    generalist surface; it does not widen the selected child specialist profile.
    """
    normalized_agent = str(agent_id or "").strip().casefold()
    if normalized_agent not in READ_ONLY_CHILD_AGENTS:
        raise ValueError("only a read-only specialist may be delegated in Phase 2")
    profile = get_agent(normalized_agent)
    if profile is None or profile.allowed_tools is None:
        raise ValueError("child specialist must have a bounded tool allowlist")

    tools = set(profile.allowed_tools)
    if parent_allowed_tools is not None:
        if isinstance(parent_allowed_tools, (str, bytes)):
            raise ValueError("parent_allowed_tools must be a collection of tool names")
        tools &= {str(tool).strip() for tool in parent_allowed_tools if str(tool).strip()}

    parent_actions = parent_allowed_tool_actions or {}
    profile_actions = dict(profile.allowed_tool_actions)
    action_rows: dict[str, tuple[str, ...]] = {}
    for tool, permitted in profile_actions.items():
        if tool not in tools:
            continue
        effective = set(permitted)
        if tool in parent_actions:
            parent_tool_actions = parent_actions[tool]
            if isinstance(parent_tool_actions, (str, bytes)):
                raise ValueError("parent tool actions must be a collection of action names")
            effective &= {str(action).strip().lower() for action in parent_tool_actions}
        if effective:
            action_rows[tool] = tuple(sorted(effective))
        else:
            tools.discard(tool)

    return TaskContract(
        task_id=task_id,
        parent_mission_id=parent_mission_id,
        agent_id=normalized_agent,
        objective=objective,
        allowed_tools=tuple(sorted(tools)),
        allowed_tool_actions=tuple(sorted(action_rows.items())),
        max_steps=max_steps,
        timeout_seconds=timeout_seconds,
        max_result_chars=max_result_chars,
        depth=depth,
        acceptance_criteria=tuple(acceptance_criteria),
    )


def validate_task_result(
    contract: TaskContract,
    result: TaskResult,
    *,
    child_mission_id: str | None = None,
) -> TaskResult:
    """Validate a child return against its immutable task identity and result budget."""
    if result.task_id != contract.task_id:
        raise ValueError("child result task ID does not match its contract")
    if result.agent_id != contract.agent_id:
        raise ValueError("child result agent ID does not match its contract")
    if child_mission_id is not None and result.child_mission_id != child_mission_id:
        raise ValueError("child result mission ID does not match its mission record")
    if len(result.summary) > contract.max_result_chars:
        raise ValueError("child result exceeds the contract result budget")
    if len(result.artifact_refs) > MAX_ARTIFACT_REFS:
        raise ValueError("child result has too many artifact references")
    return result
