from __future__ import annotations

import threading
from pathlib import Path

import pytest

from hark.agent import MissionRunner, MissionState
from hark.agent.delegation import build_task_contract


def _parent_brain(entered: threading.Event, release: threading.Event):
    def brain(_messages, system="", tools=None):
        entered.set()
        release.wait(timeout=5)
        return {"text": "Parent complete.", "tool_calls": []}
    return brain


def _child_brain(entered: threading.Event, release: threading.Event):
    def brain(_messages, system="", tools=None):
        entered.set()
        release.wait(timeout=5)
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
                threading.Event().wait(0.35)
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
    assert threading.Event().wait(0.8) is False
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
        "find", "grep", "list", "read"
    ]
    assert schemas[1]["function"]["parameters"]["properties"]["action"]["enum"] == original_file_actions

    parent_release.set()
    assert runner.wait(parent_id, timeout=3).state == MissionState.DONE
