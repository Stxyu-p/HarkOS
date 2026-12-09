from __future__ import annotations

import threading
from pathlib import Path

import pytest

from hark.agent import MissionRunner, MissionState
from hark.agent.delegation import MAX_CHILD_TASKS_PER_PARENT, build_task_contract


def _parent_brain(entered: threading.Event, release: threading.Event):
    def brain(_messages, system="", tools=None):
        entered.set()
        release.wait(timeout=30)
        return {"text": "Parent complete.", "tool_calls": []}
    return brain


def _child_brain(entered: threading.Event, release: threading.Event):
    def brain(_messages, system="", tools=None):
        entered.set()
        release.wait(timeout=5)
        return {"text": "Child research complete.", "tool_calls": []}
    return brain


def _artifact_child_brain(
    entered: threading.Event,
    attach_ready: threading.Event,
    attached: threading.Event,
    release: threading.Event,
    attach_callback,
):
    def brain(_messages, system="", tools=None):
        entered.set()
        if not attach_ready.wait(timeout=30):
            raise RuntimeError("artifact attachment gate timed out")
        attach_callback()
        attached.set()
        release.wait(timeout=30)
        return {"text": "Child research complete.", "tool_calls": []}
    return brain


def _contract(parent_id: str, task_id: str, *, max_steps: int = 3):
    return build_task_contract(
        task_id=task_id,
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Research the bounded child task",
        max_steps=max_steps,
    )


def test_child_mission_persists_parent_task_lineage_and_child_list(tmp_path: Path):
    journal = tmp_path / "missions.sqlite3"
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=journal)
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-lineage-1"),
        brain=lambda *_args, **_kwargs: {"text": "Child complete.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child = runner.wait(child_id, timeout=3)

    assert child is not None and child.state == MissionState.DONE
    assert child.parent_mission_id == parent_id
    assert child.task_id == "task-lineage-1"
    assert runner.get_mission(parent_id).child_mission_ids == [child_id]
    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE

    restored = MissionRunner(
        snapshot_root=tmp_path / "snapshots",
        journal_path=journal,
        restore_on_init=True,
    )
    restored_child = restored.get_mission(child_id)
    restored_parent = restored.get_mission(parent_id)
    assert restored_child is not None
    assert restored_parent is not None
    assert restored_child.parent_mission_id == parent_id
    assert restored_child.task_id == "task-lineage-1"
    assert restored_parent.child_mission_ids == [child_id]


def test_child_mission_requires_live_top_level_parent_and_matching_contract(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_id = runner.start_mission(
        "Parent task",
        lambda *_args, **_kwargs: {"text": "Parent complete.", "tool_calls": []},
        lambda *_args, **_kwargs: {"ok": True},
    )
    runner.wait(parent_id, timeout=3)
    other_parent_id = runner.start_mission(
        "Other parent",
        lambda *_args, **_kwargs: {"text": "Other complete.", "tool_calls": []},
        lambda *_args, **_kwargs: {"ok": True},
    )
    runner.wait(other_parent_id, timeout=3)

    with pytest.raises(ValueError, match="active parent"):
        runner.start_child_mission(
            parent_id,
            _contract(parent_id, "task-dead-parent"),
            brain=lambda *_args, **_kwargs: {"text": "Child complete.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )
    with pytest.raises(ValueError, match="parent mission ID"):
        runner.start_child_mission(
            other_parent_id,
            _contract(parent_id, "task-wrong-parent"),
            brain=lambda *_args, **_kwargs: {"text": "Child complete.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )


def test_child_mission_rejects_recursion_and_duplicate_task_ids(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-unique"),
        brain=lambda *_args, **_kwargs: {"text": "Child complete.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    runner.wait(child_id, timeout=3)

    with pytest.raises(ValueError, match="recursively"):
        runner.start_child_mission(
            child_id,
            _contract(child_id, "task-recursive"),
            brain=lambda *_args, **_kwargs: {"text": "Nested child.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )
    with pytest.raises(ValueError, match="already exists"):
        runner.start_child_mission(
            parent_id,
            _contract(parent_id, "task-unique"),
            brain=lambda *_args, **_kwargs: {"text": "Duplicate child.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_concurrency_slot_is_held_until_worker_actually_stops(tmp_path: Path):
    runner = MissionRunner(
        snapshot_root=tmp_path / "snapshots",
        journal_path=tmp_path / "missions.sqlite3",
        max_child_concurrency=1,
    )
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    child_entered, child_release = threading.Event(), threading.Event()
    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-slot-1"),
        brain=_child_brain(child_entered, child_release),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert child_entered.wait(timeout=2)
    assert runner.cancel(child_id) is True

    second_contract = _contract(parent_id, "task-slot-2")
    with pytest.raises(RuntimeError, match="concurrency limit"):
        runner.start_child_mission(
            parent_id,
            second_contract,
            brain=lambda *_args, **_kwargs: {"text": "Should not start.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )

    child = runner.get_mission(child_id)
    assert child is not None
    assert not child._done_ev.is_set()

    child_release.set()
    assert runner.wait(child_id, timeout=3).state == MissionState.CANCELLED
    second_id = runner.start_child_mission(
        parent_id,
        second_contract,
        brain=lambda *_args, **_kwargs: {"text": "Second child complete.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert runner.wait(second_id, timeout=3).state == MissionState.DONE
    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_cancelling_parent_propagates_to_children_but_does_not_claim_stopped_early(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    child_entered, child_release = threading.Event(), threading.Event()
    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-cancel-propagation"),
        brain=_child_brain(child_entered, child_release),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert child_entered.wait(timeout=2)

    assert runner.cancel(parent_id) is True
    child = runner.get_mission(child_id)
    assert child is not None
    assert child._cancel_flag is True
    assert not child._done_ev.is_set()

    child_release.set()
    parent_release.set()
    assert runner.wait(child_id, timeout=3).state == MissionState.CANCELLED
    assert runner.wait(parent_id, timeout=3).state == MissionState.CANCELLED


def test_parent_cannot_report_done_while_child_worker_is_still_active(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    child_entered, child_release = threading.Event(), threading.Event()
    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-parent-settlement"),
        brain=_child_brain(child_entered, child_release),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert child_entered.wait(timeout=2)

    parent_release.set()
    parent = runner.wait(parent_id, timeout=3)
    assert parent is not None
    assert parent.state == MissionState.FAILED
    assert "child worker" in parent.error.lower()
    child = runner.get_mission(child_id)
    assert child is not None
    assert child._cancel_flag is True
    assert not child._done_ev.is_set()

    child_release.set()
    assert runner.wait(child_id, timeout=3).state == MissionState.CANCELLED


def test_child_runtime_enforces_parent_tool_and_action_scopes(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Research parent",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
        agent_id="researcher",
        allowed_tools=frozenset({"files"}),
        allowed_tool_actions={"files": frozenset({"read"})},
    )
    assert parent_entered.wait(timeout=2)

    broad_contract = _contract(parent_id, "task-scope-broad")
    with pytest.raises(ValueError, match="parent mission tool scope"):
        runner.start_child_mission(
            parent_id,
            broad_contract,
            brain=lambda *_args, **_kwargs: {"text": "Must not start.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )

    too_many_actions = build_task_contract(
        task_id="task-scope-actions",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Read source files",
        parent_allowed_tools={"files"},
    )
    with pytest.raises(ValueError, match="parent mission action scope"):
        runner.start_child_mission(
            parent_id,
            too_many_actions,
            brain=lambda *_args, **_kwargs: {"text": "Must not start.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )

    narrow_contract = build_task_contract(
        task_id="task-scope-narrow",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Read source files",
        parent_allowed_tools={"files"},
        parent_allowed_tool_actions={"files": {"read"}},
    )
    child_id = runner.start_child_mission(
        parent_id,
        narrow_contract,
        brain=lambda *_args, **_kwargs: {"text": "Read-only child complete.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert runner.wait(child_id, timeout=3).state == MissionState.DONE
    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_runtime_falls_back_to_parent_specialist_profile_scope(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Research parent",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
        agent_id="researcher",
    )
    assert parent_entered.wait(timeout=2)

    reviewer_contract = build_task_contract(
        task_id="task-parent-profile-scope",
        parent_mission_id=parent_id,
        agent_id="reviewer",
        objective="Review this change",
    )
    with pytest.raises(ValueError, match="parent mission tool scope"):
        runner.start_child_mission(
            parent_id,
            reviewer_contract,
            brain=lambda *_args, **_kwargs: {"text": "Must not start.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_deadline_expires_after_blocking_brain_returns_without_dispatching_tools(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    child_entered, child_release = threading.Event(), threading.Event()
    dispatched: list[str] = []

    def timed_brain(_messages, system="", tools=None):
        child_entered.set()
        child_release.wait(timeout=5)
        return {
            "text": "The deadline elapsed while the model call was in flight.",
            "tool_calls": [{"name": "ask_web", "args": {"query": "must not dispatch"}}],
        }

    child_id = runner.start_child_mission(
        parent_id,
        build_task_contract(
            task_id="task-brain-deadline",
            parent_mission_id=parent_id,
            agent_id="researcher",
            objective="Research within a strict time budget",
            timeout_seconds=1,
        ),
        brain=timed_brain,
        tool_executor=lambda name, _args, **_kwargs: dispatched.append(name) or {"ok": True},
    )
    assert child_entered.wait(timeout=2)
    assert child_release.wait(timeout=1.1) is False

    child = runner.get_mission(child_id)
    assert child is not None
    assert not child._done_ev.is_set()

    child_release.set()
    child = runner.wait(child_id, timeout=3)
    assert child is not None
    assert child.state == MissionState.FAILED
    assert child.task_status == "timed_out"
    assert "timed out" in child.error.lower()
    assert dispatched == []

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_deadline_records_completed_tool_effect_before_timeout_settlement(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    tool_entered, tool_release = threading.Event(), threading.Event()
    brain_calls: list[int] = []
    dispatched: list[str] = []

    def child_brain(_messages, system="", tools=None):
        brain_calls.append(1)
        return {
            "text": "Perform one read-only source lookup.",
            "tool_calls": [{"name": "ask_web", "args": {"query": "one lookup only"}}],
        }

    def blocking_tool(name, _args, **_kwargs):
        dispatched.append(name)
        tool_entered.set()
        tool_release.wait(timeout=5)
        return {"ok": True, "result": "source lookup completed"}

    child_id = runner.start_child_mission(
        parent_id,
        build_task_contract(
            task_id="task-tool-deadline",
            parent_mission_id=parent_id,
            agent_id="researcher",
            objective="Perform one bounded source lookup",
            timeout_seconds=1,
        ),
        brain=child_brain,
        tool_executor=blocking_tool,
    )
    assert tool_entered.wait(timeout=2)
    assert tool_release.wait(timeout=1.1) is False

    child = runner.get_mission(child_id)
    assert child is not None
    assert not child._done_ev.is_set()

    tool_release.set()
    child = runner.wait(child_id, timeout=3)
    assert child is not None
    assert child.state == MissionState.FAILED
    assert child.task_status == "timed_out"
    assert brain_calls == [1]
    assert dispatched == ["ask_web"]
    assert len(child.steps) == 1
    assert child.steps[0]["output"]["result"] == "source lookup completed"
    assert child.tool_invocations[0]["state"] == "succeeded"

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_deadline_blocks_approval_resumed_after_expiry(tmp_path: Path):
    class DelayedWakeEvent:
        def __init__(self):
            self._event = threading.Event()

        def clear(self):
            self._event.clear()

        def set(self):
            self._event.set()

        def wait(self, timeout=None):
            signaled = self._event.wait(timeout)
            if signaled:
                # The approval is posted before the deadline; this fake worker
                # deliberately observes the wake only after the deadline.
                threading.Event().wait(0.9)
            return signaled

    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    dispatched_approval: list[bool] = []

    def approval_tool(_name, _args, approved=False):
        dispatched_approval.append(bool(approved))
        if not approved:
            return {"needs_approval": True, "tier": 2, "summary": "Confirm diagnostic command"}
        return {"ok": True}

    child_id = runner.start_child_mission(
        parent_id,
        build_task_contract(
            task_id="task-approval-deadline",
            parent_mission_id=parent_id,
            agent_id="architect",
            objective="Run a bounded diagnostic",
            timeout_seconds=1,
        ),
        brain=lambda *_args, **_kwargs: {
            "text": "Request a diagnostic tool.",
            "tool_calls": [{"name": "shell", "args": {"command": "read-only-diagnostic"}}],
        },
        tool_executor=approval_tool,
    )

    child = runner.get_mission(child_id)
    for _ in range(200):
        if child is not None and child.state == MissionState.WAITING_APPROVAL:
            break
        threading.Event().wait(0.01)
        child = runner.get_mission(child_id)

    assert child is not None and child.state == MissionState.WAITING_APPROVAL
    child._resume_ev = DelayedWakeEvent()
    # Preserve enough headroom for the resume persistence call on slower CI hosts.
    assert threading.Event().wait(0.1) is False
    assert runner.resume(child_id, approved=True, source="ui_click") is True

    child = runner.wait(child_id, timeout=3)
    assert child is not None
    assert child.state == MissionState.FAILED
    assert child.task_status == "timed_out"
    assert dispatched_approval == [False]

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_receives_only_contract_tool_schemas_with_action_enums_filtered(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    schemas = [
        {
            "type": "function",
            "function": {
                "name": "ask_web",
                "description": "Search public sources",
                "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "files",
                "description": "Read files",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {
                            "type": "STRING",
                            "enum": ["list", "find", "read", "grep", "write", "undo"],
                        }
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "shell",
                "description": "Run shell commands",
                "parameters": {"type": "OBJECT", "properties": {"command": {"type": "STRING"}}},
            },
        },
    ]
    original_file_actions = list(schemas[1]["function"]["parameters"]["properties"]["action"]["enum"])
    received_schemas: list[list[dict]] = []

    def observing_brain(_messages, system="", tools=None):
        received_schemas.append(tools or [])
        return {"text": "Bounded research complete.", "tool_calls": []}

    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-filter-schemas"),
        brain=observing_brain,
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
        tools=schemas,
    )
    child = runner.wait(child_id, timeout=3)
    assert child is not None and child.state == MissionState.DONE

    assert len(received_schemas) == 1
    visible = received_schemas[0]
    names = [item["function"]["name"] for item in visible]
    assert names == ["ask_web", "files"]
    assert visible[1]["function"]["parameters"]["properties"]["action"]["enum"] == [
        "list", "find", "read", "grep"
    ]
    assert schemas[1]["function"]["parameters"]["properties"]["action"]["enum"] == original_file_actions

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_parent_can_collect_only_terminal_direct_child_result_and_restore_contract(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    contract = build_task_contract(
        task_id="task-result-collection",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Compare two approaches with source evidence",
        acceptance_criteria=("Cites primary sources", "Compares trade-offs"),
    )
    child_entered, child_release = threading.Event(), threading.Event()
    child_id = runner.start_child_mission(
        parent_id,
        contract,
        brain=_child_brain(child_entered, child_release),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert child_entered.wait(timeout=2)

    with pytest.raises(RuntimeError, match="still running"):
        runner.collect_child_result(parent_id, child_id)

    child_release.set()
    child = runner.wait(child_id, timeout=3)
    assert child is not None and child.state == MissionState.DONE
    result = runner.collect_child_result(parent_id, child_id)
    assert result.task_id == contract.task_id
    assert result.child_mission_id == child_id
    assert result.agent_id == "researcher"
    assert result.status.value == "completed"
    assert result.summary == child.result
    assert result.artifact_refs == ()

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE

    restored = MissionRunner(
        snapshot_root=tmp_path / "snapshots",
        journal_path=tmp_path / "missions.sqlite3",
        restore_on_init=True,
    )
    restored_result = restored.collect_child_result(parent_id, child_id)
    assert restored_result == result


def test_parent_acceptance_requires_all_contract_criteria_and_is_durable(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    contract = build_task_contract(
        task_id="task-acceptance",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Compare two approaches",
        acceptance_criteria=("Cites primary sources", "Compares trade-offs"),
    )
    child_id = runner.start_child_mission(
        parent_id,
        contract,
        brain=lambda *_args, **_kwargs: {
            "text": "Comparison complete with citations and trade-offs.",
            "tool_calls": [],
        },
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert runner.wait(child_id, timeout=3).state == MissionState.DONE

    with pytest.raises(ValueError, match="all acceptance criteria"):
        runner.accept_child_result(
            parent_id,
            child_id,
            accepted=True,
            note="Looks good.",
            criteria_met=("Cites primary sources",),
        )

    receipt = runner.accept_child_result(
        parent_id,
        child_id,
        accepted=True,
        note="Both criteria are supported by the returned research summary.",
        criteria_met=("Cites primary sources", "Compares trade-offs"),
    )
    assert receipt.decision.value == "accepted"
    assert receipt.criteria_met == ("Cites primary sources", "Compares trade-offs")
    assert receipt.child_mission_id == child_id

    # Repeating the same decision is idempotent; changing a terminal decision is forbidden.
    assert runner.accept_child_result(
        parent_id,
        child_id,
        accepted=True,
        note="Both criteria are supported by the returned research summary.",
        criteria_met=("Cites primary sources", "Compares trade-offs"),
    ) == receipt
    with pytest.raises(ValueError, match="already been reviewed"):
        runner.accept_child_result(
            parent_id,
            child_id,
            accepted=False,
            note="Changed my mind.",
        )

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE

    restored = MissionRunner(
        snapshot_root=tmp_path / "snapshots",
        journal_path=tmp_path / "missions.sqlite3",
        restore_on_init=True,
    )
    assert restored.get_child_acceptance(parent_id, child_id) == receipt


def test_parent_may_reject_failed_child_but_cannot_accept_it(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    contract = build_task_contract(
        task_id="task-reject-failed",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Research a topic",
        acceptance_criteria=("Provides source evidence",),
    )

    def failing_brain(*_args, **_kwargs):
        raise RuntimeError("Research provider failed")

    child_id = runner.start_child_mission(
        parent_id,
        contract,
        brain=failing_brain,
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child = runner.wait(child_id, timeout=3)
    assert child is not None and child.state == MissionState.FAILED

    with pytest.raises(ValueError, match="only a completed child"):
        runner.accept_child_result(
            parent_id,
            child_id,
            accepted=True,
            note="Accept",
            criteria_met=("Provides source evidence",),
        )

    rejected = runner.accept_child_result(
        parent_id,
        child_id,
        accepted=False,
        note="The child failed before producing evidence.",
    )
    assert rejected.decision.value == "rejected"
    assert rejected.result_status.value == "failed"

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_parent_cannot_accept_non_child_or_review_after_parent_is_terminal(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)
    other_parent_entered, other_parent_release = threading.Event(), threading.Event()
    other_parent_id = runner.start_mission(
        "Other parent",
        _parent_brain(other_parent_entered, other_parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert other_parent_entered.wait(timeout=2)
    other_child_contract = build_task_contract(
        task_id="task-other-parent-child",
        parent_mission_id=other_parent_id,
        agent_id="researcher",
        objective="Research independently",
    )
    other_child_id = runner.start_child_mission(
        other_parent_id,
        other_child_contract,
        brain=lambda *_args, **_kwargs: {"text": "Independent result.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert runner.wait(other_child_id, timeout=3).state == MissionState.DONE
    other_parent_release.set()
    assert runner.wait(other_parent_id, timeout=3).state == MissionState.DONE

    own_child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-own-child"),
        brain=lambda *_args, **_kwargs: {"text": "Owned child result.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    assert runner.wait(own_child_id, timeout=3).state == MissionState.DONE

    with pytest.raises(ValueError, match="not a direct child"):
        runner.collect_child_result(parent_id, other_child_id)

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE
    with pytest.raises(ValueError, match="active parent"):
        runner.accept_child_result(
            parent_id,
            own_child_id,
            accepted=False,
            note="This parent is already finished.",
        )


def test_parent_has_a_fixed_total_child_task_budget(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    for index in range(MAX_CHILD_TASKS_PER_PARENT):
        child_id = runner.start_child_mission(
            parent_id,
            _contract(parent_id, f"task-budget-{index}"),
            brain=lambda *_args, **_kwargs: {"text": "Child result.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )
        assert runner.wait(child_id, timeout=3).state == MissionState.DONE

    with pytest.raises(RuntimeError, match="child-task limit"):
        runner.start_child_mission(
            parent_id,
            _contract(parent_id, "task-budget-overflow"),
            brain=lambda *_args, **_kwargs: {"text": "Must not start.", "tool_calls": []},
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
        )

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_artifact_is_owned_persisted_collected_and_read_by_parent(tmp_path: Path):
    journal = tmp_path / "missions.sqlite3"
    snapshot_root = tmp_path / "snapshots"
    runner = MissionRunner(snapshot_root=snapshot_root, journal_path=journal)
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    contract = build_task_contract(
        task_id="task-artifact-handoff",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Collect source-backed research",
        acceptance_criteria=("Provides source evidence",),
    )
    child_entered, child_release = threading.Event(), threading.Event()
    attach_ready, attached = threading.Event(), threading.Event()
    data = b"# Findings\nEvidence is stored by content hash.\n"
    child_id_holder: list[str] = []
    refs = []

    def attach():
        refs.append(runner.attach_child_artifact(
            parent_id,
            child_id_holder[0],
            data,
            filename="findings.md",
            media_type="text/markdown",
        ))

    child_id = runner.start_child_mission(
        parent_id,
        contract,
        brain=_artifact_child_brain(child_entered, attach_ready, attached, child_release, attach),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child_id_holder.append(child_id)
    assert child_entered.wait(timeout=2)
    with pytest.raises(RuntimeError, match="child worker thread"):
        runner.attach_child_artifact(
            parent_id, child_id, b"outside caller",
            filename="outside.txt", media_type="text/plain",
        )
    attach_ready.set()
    assert attached.wait(timeout=2)
    ref = refs[0]
    assert ref.parent_mission_id == parent_id
    assert ref.task_id == contract.task_id
    assert ref.child_mission_id == child_id
    assert runner.list_child_artifacts(parent_id, child_id) == (ref,)

    child_release.set()
    child = runner.wait(child_id, timeout=3)
    assert child is not None and child.state == MissionState.DONE
    result = runner.collect_child_result(parent_id, child_id)
    assert result.artifact_refs == (ref.artifact_id,)
    assert runner.read_child_artifact(parent_id, child_id, ref.artifact_id) == data

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE

    restored = MissionRunner(
        snapshot_root=snapshot_root,
        journal_path=journal,
        restore_on_init=True,
    )
    assert restored.list_child_artifacts(parent_id, child_id) == (ref,)
    assert restored.collect_child_result(parent_id, child_id) == result
    assert restored.read_child_artifact(parent_id, child_id, ref.artifact_id) == data


def test_child_artifact_attachment_rejects_foreign_and_finished_missions(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)
    other_parent_entered, other_parent_release = threading.Event(), threading.Event()
    other_parent_id = runner.start_mission(
        "Other parent task",
        _parent_brain(other_parent_entered, other_parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert other_parent_entered.wait(timeout=2)
    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-artifact-owner"),
        brain=lambda *_args, **_kwargs: {"text": "Child complete.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child = runner.wait(child_id, timeout=3)
    assert child is not None and child.state == MissionState.DONE

    with pytest.raises(ValueError, match="direct child"):
        runner.attach_child_artifact(
            other_parent_id,
            child_id,
            b"not allowed",
            filename="foreign.txt",
            media_type="text/plain",
        )
    with pytest.raises(RuntimeError, match="active child"):
        runner.attach_child_artifact(
            parent_id,
            child_id,
            b"too late",
            filename="late.txt",
            media_type="text/plain",
        )

    parent_release.set()
    other_parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE
    assert runner.wait(other_parent_id, timeout=3).state == MissionState.DONE


def test_child_artifact_count_is_bounded(tmp_path: Path):
    from hark.agent.artifacts import (
        MAX_ARTIFACT_BYTES_PER_CHILD,
        MAX_ARTIFACTS_PER_CHILD,
    )

    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)
    child_entered, child_release = threading.Event(), threading.Event()
    attach_ready, attached = threading.Event(), threading.Event()
    child_id_holder: list[str] = []
    attach_errors = []
    data = b"x" * (MAX_ARTIFACT_BYTES_PER_CHILD // MAX_ARTIFACTS_PER_CHILD)

    def attach_all():
        for index in range(MAX_ARTIFACTS_PER_CHILD):
            runner.attach_child_artifact(
                parent_id,
                child_id_holder[0],
                data,
                filename=f"evidence-{index}.bin",
                media_type="application/octet-stream",
            )
        try:
            runner.attach_child_artifact(
                parent_id,
                child_id_holder[0],
                b"x",
                filename="overflow.bin",
                media_type="application/octet-stream",
            )
        except ValueError as exc:
            attach_errors.append(str(exc))

    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-artifact-budget"),
        brain=_artifact_child_brain(child_entered, attach_ready, attached, child_release, attach_all),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child_id_holder.append(child_id)
    assert child_entered.wait(timeout=2)
    attach_ready.set()
    assert attached.wait(timeout=5)
    assert attach_errors and "artifact count" in attach_errors[0]

    child_release.set()
    assert runner.wait(child_id, timeout=3).state == MissionState.DONE
    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_artifact_total_size_is_bounded(tmp_path: Path):
    from hark.agent.artifacts import (
        MAX_ARTIFACT_BYTES,
        MAX_ARTIFACT_BYTES_PER_CHILD,
    )

    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)
    child_entered, child_release = threading.Event(), threading.Event()
    attach_ready, attached = threading.Event(), threading.Event()
    child_id_holder: list[str] = []
    attach_errors = []

    def attach_total():
        two_mib = b"x" * MAX_ARTIFACT_BYTES
        runner.attach_child_artifact(
            parent_id, child_id_holder[0], two_mib,
            filename="part-1.bin", media_type="application/octet-stream",
        )
        runner.attach_child_artifact(
            parent_id, child_id_holder[0], two_mib,
            filename="part-2.bin", media_type="application/octet-stream",
        )
        runner.attach_child_artifact(
            parent_id, child_id_holder[0],
            b"x" * (MAX_ARTIFACT_BYTES_PER_CHILD - 2 * MAX_ARTIFACT_BYTES),
            filename="part-3.bin", media_type="application/octet-stream",
        )
        try:
            runner.attach_child_artifact(
                parent_id, child_id_holder[0], b"x",
                filename="overflow.bin", media_type="application/octet-stream",
            )
        except ValueError as exc:
            attach_errors.append(str(exc))

    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-artifact-total-size"),
        brain=_artifact_child_brain(child_entered, attach_ready, attached, child_release, attach_total),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child_id_holder.append(child_id)
    assert child_entered.wait(timeout=2)
    attach_ready.set()
    assert attached.wait(timeout=5)
    assert attach_errors and "total limit" in attach_errors[0]

    child_release.set()
    assert runner.wait(child_id, timeout=3).state == MissionState.DONE
    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_child_result_collection_fails_closed_when_artifact_blob_is_corrupt(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)
    child_entered, child_release = threading.Event(), threading.Event()
    attach_ready, attached = threading.Event(), threading.Event()
    child_id_holder: list[str] = []
    refs = []

    def attach():
        refs.append(runner.attach_child_artifact(
            parent_id, child_id_holder[0], b"trusted before corruption",
            filename="evidence.txt", media_type="text/plain",
        ))

    child_id = runner.start_child_mission(
        parent_id,
        _contract(parent_id, "task-artifact-corrupt"),
        brain=_artifact_child_brain(child_entered, attach_ready, attached, child_release, attach),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child_id_holder.append(child_id)
    assert child_entered.wait(timeout=2)
    attach_ready.set()
    assert attached.wait(timeout=2)
    ref = refs[0]
    child_release.set()
    assert runner.wait(child_id, timeout=3).state == MissionState.DONE

    runner._artifact_store.blob_path(ref.sha256).write_bytes(b"x" * len(b"trusted before corruption"))
    with pytest.raises(ValueError, match="SHA-256"):
        runner.collect_child_result(parent_id, child_id)
    with pytest.raises(ValueError, match="SHA-256"):
        runner.accept_child_result(
            parent_id,
            child_id,
            accepted=True,
            note="Cannot accept corrupted evidence.",
            criteria_met=(),
        )

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE


def test_parent_acceptance_digest_binds_artifact_content_metadata(tmp_path: Path):
    from hark.agent.runner import _canonical_digest

    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    parent_id = runner.start_mission(
        "Parent task",
        _parent_brain(parent_entered, parent_release),
        lambda *_args, **_kwargs: {"ok": True},
    )
    assert parent_entered.wait(timeout=2)

    contract = build_task_contract(
        task_id="task-artifact-digest",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Produce source-backed findings",
        acceptance_criteria=("Includes an evidence artifact",),
    )
    child_entered, child_release = threading.Event(), threading.Event()
    attach_ready, attached = threading.Event(), threading.Event()
    child_id_holder: list[str] = []
    refs = []

    def attach():
        refs.append(runner.attach_child_artifact(
            parent_id, child_id_holder[0], b"verified content bytes",
            filename="evidence.txt", media_type="text/plain",
        ))

    child_id = runner.start_child_mission(
        parent_id,
        contract,
        brain=_artifact_child_brain(child_entered, attach_ready, attached, child_release, attach),
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
    )
    child_id_holder.append(child_id)
    assert child_entered.wait(timeout=2)
    attach_ready.set()
    assert attached.wait(timeout=2)
    ref = refs[0]
    child_release.set()
    child = runner.wait(child_id, timeout=3)
    assert child is not None and child.state == MissionState.DONE
    result = runner.collect_child_result(parent_id, child_id)
    receipt = runner.accept_child_result(
        parent_id,
        child_id,
        accepted=True,
        note="The evidence artifact is attached and integrity-checked.",
        criteria_met=("Includes an evidence artifact",),
    )

    expected_digest = _canonical_digest({
        "task_id": result.task_id,
        "child_mission_id": result.child_mission_id,
        "agent_id": result.agent_id,
        "status": result.status.value,
        "summary": result.summary,
        "artifacts": [{
            "artifact_id": ref.artifact_id,
            "sha256": ref.sha256,
            "size_bytes": ref.size_bytes,
            "media_type": ref.media_type,
        }],
    })
    assert receipt.result_digest == expected_digest

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE
