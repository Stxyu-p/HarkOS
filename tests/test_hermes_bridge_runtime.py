from __future__ import annotations

import json
import secrets
from pathlib import Path

import pytest

from hark.agent.delegation import build_task_contract
from hark.agent.runner import MissionRunner, MissionState
from hark.agent.delegation import TaskStatus


SAFE_TOOLS = frozenset({"ask_web", "recall_memory", "files"})
READ_ACTIONS = frozenset({"list", "find", "read", "grep"})


def _runner(tmp_path: Path) -> MissionRunner:
    return MissionRunner(
        snapshot_root=tmp_path / "snapshots",
        journal_path=tmp_path / "missions.sqlite3",
        artifact_root=tmp_path / "artifacts",
    )


def _parent(runner: MissionRunner, conversation_id: str = "hermes-conversation-1") -> str:
    return runner.create_external_parent(
        conversation_id,
        "Coordinate bounded research tasks in this Hermes conversation.",
    )


def _child(
    runner: MissionRunner,
    parent_id: str,
    *,
    task_id: str = "task-external-1",
    token: str | None = None,
    provider_child_id: str = "hermes-subagent-1",
    max_steps: int = 3,
    timeout_seconds: int = 60,
):
    token = token or secrets.token_urlsafe(32)
    contract = build_task_contract(
        task_id=task_id,
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Research primary sources with read-only HARK tools.",
        parent_allowed_tools=SAFE_TOOLS,
        parent_allowed_tool_actions={"files": READ_ACTIONS},
        max_steps=max_steps,
        timeout_seconds=timeout_seconds,
        acceptance_criteria=("Includes source-backed findings",),
    )
    child_id = runner.start_external_child_mission(
        parent_id,
        "hermes-conversation-1",
        contract,
        capability_token=token,
        provider_child_id=provider_child_id,
        timeout_seconds=timeout_seconds,
    )
    return child_id, token, contract


def test_external_parent_is_stable_per_conversation_and_isolated_between_conversations(tmp_path):
    runner = _runner(tmp_path)
    first = _parent(runner, "conversation-a")
    same = _parent(runner, "conversation-a")
    other = _parent(runner, "conversation-b")

    assert same == first
    assert other != first
    assert runner.get_mission(first).external_runtime["kind"] == "hermes_parent"
    assert runner.get_mission(other).external_runtime["conversation_sha256"] != (
        runner.get_mission(first).external_runtime["conversation_sha256"]
    )


def test_external_parent_and_child_journal_never_persist_raw_capabilities_or_conversation_ids(tmp_path):
    runner = _runner(tmp_path)
    conversation_id = "private-hermes-conversation"
    token = "capability-token-must-never-be-stored-123456"
    parent_id = _parent(runner, conversation_id)
    child_id, _, _ = _child(runner, parent_id, token=token)

    serialized_public = json.dumps(runner.get_mission(child_id).to_dict(), ensure_ascii=False)
    journal_payload = json.dumps(runner._journal.load_all(), ensure_ascii=False)
    assert token not in serialized_public
    assert token not in journal_payload
    assert conversation_id not in serialized_public
    assert conversation_id not in journal_payload
    assert runner.get_mission(child_id).external_runtime["token_sha256"] not in serialized_public


def test_external_child_execution_checks_capability_conversation_scope_and_tier(tmp_path):
    runner = _runner(tmp_path)
    parent_id = _parent(runner)
    child_id, token, _ = _child(runner, parent_id)
    called = []

    with pytest.raises(PermissionError, match="capability"):
        runner.execute_external_child_tool(
            parent_id, child_id, "wrong-token", "hermes-conversation-1",
            "ask_web", {"query": "primary sources"},
            executor=lambda name, args: called.append((name, args)),
            tier_resolver=lambda name, args: 0,
        )
    with pytest.raises(PermissionError, match="conversation"):
        runner.execute_external_child_tool(
            parent_id, child_id, token, "another-conversation",
            "ask_web", {"query": "primary sources"},
            executor=lambda name, args: called.append((name, args)),
            tier_resolver=lambda name, args: 0,
        )
    with pytest.raises(PermissionError, match="not allowed"):
        runner.execute_external_child_tool(
            parent_id, child_id, token, "hermes-conversation-1",
            "shell", {"command": "whoami"},
            executor=lambda name, args: called.append((name, args)),
            tier_resolver=lambda name, args: 0,
        )
    with pytest.raises(PermissionError, match="action"):
        runner.execute_external_child_tool(
            parent_id, child_id, token, "hermes-conversation-1",
            "files", {"action": "write", "path": "README.md", "content": "no"},
            executor=lambda name, args: called.append((name, args)),
            tier_resolver=lambda name, args: 0,
        )
    with pytest.raises(PermissionError, match="approval|tier"):
        runner.execute_external_child_tool(
            parent_id, child_id, token, "hermes-conversation-1",
            "files", {"action": "read", "path": "README.md"},
            executor=lambda name, args: called.append((name, args)),
            tier_resolver=lambda name, args: 2,
        )
    assert called == []


def test_external_child_counts_calls_before_dispatch_and_does_not_refund_failures(tmp_path):
    runner = _runner(tmp_path)
    parent_id = _parent(runner)
    child_id, token, _ = _child(runner, parent_id, max_steps=1)
    calls = []

    def failing_executor(name, args):
        calls.append((name, args))
        raise RuntimeError("provider unavailable")

    with pytest.raises(RuntimeError, match="provider unavailable"):
        runner.execute_external_child_tool(
            parent_id, child_id, token, "hermes-conversation-1",
            "ask_web", {"query": "primary source"},
            executor=failing_executor,
            tier_resolver=lambda name, args: 0,
        )
    assert len(calls) == 1
    assert runner.get_mission(child_id).external_runtime["tool_calls"] == 1
    with pytest.raises(RuntimeError, match="step limit"):
        runner.execute_external_child_tool(
            parent_id, child_id, token, "hermes-conversation-1",
            "ask_web", {"query": "retry the same call"},
            executor=lambda name, args: {"ok": True},
            tier_resolver=lambda name, args: 0,
        )


def test_external_child_attaches_redacted_evidence_and_parent_can_accept_terminal_result(tmp_path):
    runner = _runner(tmp_path)
    parent_id = _parent(runner)
    token = "one-time-child-capability-secret-987654321"
    child_id, _, contract = _child(runner, parent_id, token=token)
    content = f"Findings use this token only internally: {token}\nPrimary source confirms the claim."

    ref = runner.attach_external_child_artifact(
        parent_id, child_id, token, "hermes-conversation-1",
        content.encode("utf-8"),
        filename="findings.md",
        media_type="text/markdown",
    )
    child = runner.complete_external_child_mission(
        parent_id, child_id, "hermes-conversation-1", "hermes-subagent-1",
        provider_state="SUCCEEDED",
        summary=f"Compared primary sources. {token}",
        provider_terminal=True,
    )

    assert child.state == MissionState.DONE
    assert child.task_status == TaskStatus.COMPLETED.value
    assert runner.read_child_artifact(parent_id, child_id, ref.artifact_id).decode("utf-8").find(token) == -1
    assert token not in child.result
    receipt = runner.accept_child_result(
        parent_id, child_id,
        accepted=True,
        note="Reviewed the source-backed findings.",
        criteria_met=contract.acceptance_criteria,
    )
    assert receipt.decision.value == "accepted"
    assert receipt.result_digest


def test_external_child_capability_revocation_blocks_future_calls_until_reconciled(tmp_path):
    runner = _runner(tmp_path)
    parent_id = _parent(runner)
    child_id, token, _ = _child(runner, parent_id)
    runner.revoke_external_child_capability(
        parent_id, child_id, "hermes-conversation-1", reason="Cancellation requested"
    )

    with pytest.raises(PermissionError, match="revoked|capability"):
        runner.execute_external_child_tool(
            parent_id, child_id, token, "hermes-conversation-1",
            "ask_web", {"query": "must be blocked"},
            executor=lambda *_args: {"ok": True},
            tier_resolver=lambda *_args: 0,
        )
    child = runner.get_mission(child_id)
    assert child.state == MissionState.EXECUTING
    assert child.external_runtime["slot_held"] is True
    assert child._done_ev.is_set() is False

    settled = runner.complete_external_child_mission(
        parent_id, child_id, "hermes-conversation-1", "hermes-subagent-1",
        provider_state="CANCELLED",
        summary="Cancellation completed.",
        provider_terminal=True,
    )
    assert settled.state == MissionState.CANCELLED
    assert settled.external_runtime["slot_held"] is False


def test_external_child_restore_revokes_capability_and_marks_inflight_work_interrupted(tmp_path):
    journal = tmp_path / "missions.sqlite3"
    snapshot_root = tmp_path / "snapshots"
    artifacts = tmp_path / "artifacts"
    runner = MissionRunner(snapshot_root=snapshot_root, journal_path=journal, artifact_root=artifacts)
    parent_id = _parent(runner)
    child_id, token, _ = _child(runner, parent_id)

    restored = MissionRunner(
        snapshot_root=snapshot_root,
        journal_path=journal,
        artifact_root=artifacts,
        restore_on_init=True,
    )
    child = restored.get_mission(child_id)
    parent = restored.get_mission(parent_id)
    assert child is not None and child.state == MissionState.INTERRUPTED
    assert child.task_status == TaskStatus.INTERRUPTED.value
    assert child.external_runtime["token_sha256"] == ""
    assert child.external_runtime["slot_held"] is False
    assert parent is not None and parent.state == MissionState.INTERRUPTED
    with pytest.raises(PermissionError, match="capability|active"):
        restored.execute_external_child_tool(
            parent_id, child_id, token, "hermes-conversation-1",
            "ask_web", {"query": "must not resume"},
            executor=lambda *_args: {"ok": True},
            tier_resolver=lambda *_args: 0,
        )


def test_external_child_rejects_tool_scopes_wider_than_the_bridge_baseline(tmp_path):
    runner = _runner(tmp_path)
    parent_id = _parent(runner)
    token = secrets.token_urlsafe(32)
    contract = build_task_contract(
        task_id="task-unsafe",
        parent_mission_id=parent_id,
        agent_id="architect",
        objective="Attempt a shell-capable contract.",
        parent_allowed_tools=frozenset({"ask_web", "recall_memory", "files", "shell"}),
        parent_allowed_tool_actions={"files": READ_ACTIONS},
        acceptance_criteria=("Must be rejected",),
    )
    with pytest.raises(ValueError, match="bridge allowlist|external runtime"):
        runner.start_external_child_mission(
            parent_id, "hermes-conversation-1", contract,
            capability_token=token,
            provider_child_id="hermes-subagent-unsafe",
            timeout_seconds=60,
        )
