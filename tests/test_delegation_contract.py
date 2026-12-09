from __future__ import annotations

import pytest

from hark.agent.delegation import (
    TaskContract,
    TaskResult,
    TaskStatus,
    build_task_contract,
    validate_task_result,
)


def test_child_contract_is_immutable_and_has_bounded_execution_budget():
    contract = build_task_contract(
        task_id="task-001",
        parent_mission_id="mission-parent",
        agent_id="researcher",
        objective="Compare two memory architectures",
        max_steps=4,
        timeout_seconds=45,
        max_result_chars=3000,
    )

    assert contract.task_id == "task-001"
    assert contract.parent_mission_id == "mission-parent"
    assert contract.depth == 1
    assert contract.max_steps == 4
    assert contract.timeout_seconds == 45
    assert "files" in contract.allowed_tools
    with pytest.raises((AttributeError, TypeError)):
        contract.max_steps = 99


def test_child_contract_cannot_escalate_parent_tool_or_action_scope():
    contract = build_task_contract(
        task_id="task-002",
        parent_mission_id="mission-parent",
        agent_id="reviewer",
        objective="Review the implementation",
        parent_allowed_tools={"files", "ask_web"},
        parent_allowed_tool_actions={"files": {"read", "grep"}},
    )

    assert set(contract.allowed_tools) <= {"files", "ask_web"}
    assert dict(contract.allowed_tool_actions)["files"] == ("grep", "read")


@pytest.mark.parametrize("agent_id", ["generalist", "implementer", "missing"])
def test_phase_two_child_contract_rejects_unbounded_or_mutating_roles(agent_id: str):
    with pytest.raises(ValueError, match="read-only specialist"):
        build_task_contract(
            task_id="task-003",
            parent_mission_id="mission-parent",
            agent_id=agent_id,
            objective="Do bounded child work",
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_steps", 0),
        ("max_steps", 9),
        ("timeout_seconds", 0),
        ("timeout_seconds", 301),
        ("max_result_chars", 0),
        ("max_result_chars", 12001),
        ("depth", 2),
    ],
)
def test_child_contract_rejects_invalid_resource_limits(field: str, value: int):
    kwargs = {"max_steps": 5, "timeout_seconds": 60, "max_result_chars": 4000}
    kwargs[field] = value
    with pytest.raises(ValueError):
        build_task_contract(
            task_id="task-004",
            parent_mission_id="mission-parent",
            agent_id="researcher",
            objective="Do bounded research",
            **kwargs,
        )


def test_child_contract_rejects_empty_identity_and_objective():
    with pytest.raises(ValueError):
        build_task_contract(
            task_id="",
            parent_mission_id="mission-parent",
            agent_id="researcher",
            objective="Research",
        )
    with pytest.raises(ValueError):
        build_task_contract(
            task_id="task-005",
            parent_mission_id="",
            agent_id="researcher",
            objective="Research",
        )
    with pytest.raises(ValueError):
        build_task_contract(
            task_id="task-006",
            parent_mission_id="mission-parent",
            agent_id="researcher",
            objective="   ",
        )


def test_child_result_must_match_contract_identity_and_budget():
    contract = build_task_contract(
        task_id="task-007",
        parent_mission_id="mission-parent",
        agent_id="researcher",
        objective="Research a design pattern",
        max_result_chars=30,
    )
    result = TaskResult(
        task_id="task-007",
        agent_id="researcher",
        status=TaskStatus.COMPLETED,
        summary="Found two useful patterns.",
        artifact_refs=("artifact-001",),
    )

    assert validate_task_result(contract, result) is result


def test_child_result_cannot_claim_an_unrecognized_task_or_agent():
    contract = build_task_contract(
        task_id="task-008",
        parent_mission_id="mission-parent",
        agent_id="researcher",
        objective="Research a design pattern",
    )
    wrong_task = TaskResult(
        task_id="task-other",
        agent_id="researcher",
        status=TaskStatus.COMPLETED,
        summary="Done",
    )
    wrong_agent = TaskResult(
        task_id="task-008",
        agent_id="reviewer",
        status=TaskStatus.COMPLETED,
        summary="Done",
    )

    with pytest.raises(ValueError, match="task ID"):
        validate_task_result(contract, wrong_task)
    with pytest.raises(ValueError, match="agent ID"):
        validate_task_result(contract, wrong_agent)


def test_child_result_is_bounded_and_does_not_equate_execution_with_acceptance():
    contract = build_task_contract(
        task_id="task-009",
        parent_mission_id="mission-parent",
        agent_id="researcher",
        objective="Research",
        max_result_chars=8,
    )
    oversized = TaskResult(
        task_id="task-009",
        agent_id="researcher",
        status=TaskStatus.COMPLETED,
        summary="This summary is too long",
    )
    assert TaskStatus.COMPLETED.value == "completed"
    assert not hasattr(oversized, "accepted")
    with pytest.raises(ValueError, match="result budget"):
        validate_task_result(contract, oversized)


def test_child_result_rejects_too_many_or_invalid_artifact_references():
    contract = build_task_contract(
        task_id="task-010",
        parent_mission_id="mission-parent",
        agent_id="researcher",
        objective="Research",
    )
    with pytest.raises(ValueError, match="artifact"):
        TaskResult(
            task_id="task-010",
            agent_id="researcher",
            status=TaskStatus.COMPLETED,
            summary="Done",
            artifact_refs=tuple(f"artifact-{i}" for i in range(11)),
        )
    with pytest.raises(ValueError, match="artifact"):
        TaskResult(
            task_id="task-010",
            agent_id="researcher",
            status=TaskStatus.COMPLETED,
            summary="Done",
            artifact_refs=("",),
        )


def test_direct_child_contract_keeps_profile_action_limits_when_omitted():
    from hark.agent.delegation import TaskContract

    contract = TaskContract(
        task_id="task-011",
        parent_mission_id="mission-parent",
        agent_id="researcher",
        objective="Read relevant source files",
        allowed_tools=("files",),
    )

    assert dict(contract.allowed_tool_actions)["files"] == ("find", "grep", "list", "read")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_steps", 2.5),
        ("max_steps", True),
        ("timeout_seconds", 2.5),
        ("timeout_seconds", False),
        ("max_result_chars", 4000.5),
        ("max_result_chars", True),
    ],
)
def test_child_contract_rejects_non_integer_resource_limits(field: str, value: object):
    kwargs = {"max_steps": 5, "timeout_seconds": 60, "max_result_chars": 4000}
    kwargs[field] = value
    with pytest.raises(ValueError):
        build_task_contract(
            task_id="task-012",
            parent_mission_id="mission-parent",
            agent_id="researcher",
            objective="Read source files",
            **kwargs,
        )
