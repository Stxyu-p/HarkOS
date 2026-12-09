from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

from hark.agent.delegation import build_task_contract
from hark.agent.runner import MissionRunner, MissionState


def _tool_schema(name: str, properties: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"Test tool {name}",
            "parameters": {
                "type": "object",
                "properties": properties or {},
            },
        },
    }


def _base_tools() -> list[dict[str, Any]]:
    return [
        _tool_schema("ask_web", {"query": {"type": "string"}}),
        _tool_schema("recall_memory", {"query": {"type": "string"}}),
        _tool_schema(
            "files",
            {
                "action": {"type": "string", "enum": ["list", "find", "read", "grep", "write"]},
                "path": {"type": "string"},
            },
        ),
        _tool_schema("shell", {"command": {"type": "string"}}),
    ]


def _tool_names(tools: list[dict[str, Any]] | None) -> set[str]:
    return {
        str(item.get("function", {}).get("name") or "")
        for item in (tools or [])
        if isinstance(item, dict)
    }


def _last_tool_output(messages: list[dict[str, Any]], name: str) -> dict[str, Any]:
    matches = [
        item for item in messages
        if item.get("role") == "tool" and item.get("name") == name
    ]
    assert matches, f"missing tool response for {name}"
    return json.loads(str(matches[-1].get("content") or "{}"))


def test_parent_gets_bounded_delegation_tools_and_full_child_lifecycle(tmp_path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_tools_seen: list[set[str]] = []
    child_tools_seen: list[set[str]] = []
    child_schemas_seen: list[list[dict[str, Any]]] = []
    parent_turn = {"count": 0}
    parent_id_holder: list[str] = []
    child_id_holder: list[str] = []
    parent_id_ready = threading.Event()
    child_id_ready = threading.Event()
    generic_calls: list[tuple[str, dict[str, Any]]] = []
    artifact_bytes = b"Source evidence captured by the child worker."

    def brain(messages, system="", tools=None):
        goal = str(messages[0].get("content") or "")
        names = _tool_names(tools)
        if goal == "parent orchestration":
            parent_tools_seen.append(names)
            parent_turn["count"] += 1
            turn = parent_turn["count"]
            if turn == 1:
                return {
                    "text": "Start a researcher child.",
                    "tool_calls": [{
                        "name": "delegate_start",
                        "id": "call-start",
                        "args": {
                            "agent_id": "researcher",
                            "objective": "Investigate the primary sources",
                            "max_steps": 3,
                            "timeout_seconds": 30,
                            "acceptance_criteria": ["Includes source-backed findings"],
                        },
                    }],
                }
            child_id = _last_tool_output(messages, "delegate_start")["child_mission_id"]
            if turn == 2:
                child_id_holder.append(child_id)
                child_id_ready.set()
                return {
                    "text": "Wait for the researcher.",
                    "tool_calls": [{
                        "name": "delegate_wait",
                        "id": "call-wait",
                        "args": {"child_mission_id": child_id, "wait_seconds": 3},
                    }],
                }
            if turn == 3:
                return {
                    "text": "Read the child result.",
                    "tool_calls": [{
                        "name": "delegate_read_result",
                        "id": "call-read-metadata",
                        "args": {"child_mission_id": child_id},
                    }],
                }
            if turn == 4:
                metadata = _last_tool_output(messages, "delegate_read_result")
                artifact_id = metadata["artifacts"][0]["artifact_id"]
                return {
                    "text": "Inspect the evidence artifact.",
                    "tool_calls": [{
                        "name": "delegate_read_result",
                        "id": "call-read-content",
                        "args": {"child_mission_id": child_id, "artifact_id": artifact_id},
                    }],
                }
            if turn == 5:
                evidence = _last_tool_output(messages, "delegate_read_result")
                assert evidence["artifact_content"] == artifact_bytes.decode("utf-8")
                assert evidence["artifact_content_untrusted"] is True
                return {
                    "text": "Accept the reviewed result.",
                    "tool_calls": [{
                        "name": "delegate_accept",
                        "id": "call-accept",
                        "args": {
                            "child_mission_id": child_id,
                            "accepted": True,
                            "note": "The source-backed findings meet the declared criterion.",
                            "criteria_met": ["Includes source-backed findings"],
                        },
                    }],
                }
            return {"text": "Child result reviewed and accepted.", "tool_calls": []}

        child_tools_seen.append(names)
        child_schemas_seen.append(list(tools or []))
        assert parent_id_ready.wait(timeout=5)
        assert child_id_ready.wait(timeout=5)
        runner.attach_child_artifact(
            parent_id_holder[0],
            child_id_holder[0],
            artifact_bytes,
            filename="source-evidence.txt",
            media_type="text/plain",
        )
        return {"text": "Compared the primary sources and recorded the findings.", "tool_calls": []}

    def tool_executor(name, args, **kwargs):
        generic_calls.append((name, dict(args)))
        return {"ok": True}

    parent_id = runner.start_mission(
        "parent orchestration",
        brain,
        tool_executor,
        tools=_base_tools(),
        max_steps=8,
    )
    parent_id_holder.append(parent_id)
    parent_id_ready.set()
    parent = runner.wait(parent_id, timeout=8)
    assert parent is not None and parent.state == MissionState.DONE

    assert parent_tools_seen
    assert {
        "delegate_start",
        "delegate_wait",
        "delegate_read_result",
        "delegate_accept",
    } <= parent_tools_seen[0]
    assert len(parent.child_mission_ids) == 1
    child_id = parent.child_mission_ids[0]
    child = runner.get_mission(child_id)
    assert child is not None and child.state == MissionState.DONE
    assert child_tools_seen
    assert not any(name.startswith("delegate_") for name in child_tools_seen[0])
    assert "shell" not in child_tools_seen[0]
    child_files = next(
        item["function"]["parameters"]
        for item in child_schemas_seen[0]
        if item["function"]["name"] == "files"
    )
    assert child_files["properties"]["action"]["enum"] == ["list", "find", "read", "grep"]
    source_files = next(
        item["function"]["parameters"]
        for item in _base_tools()
        if item["function"]["name"] == "files"
    )
    assert "write" in source_files["properties"]["action"]["enum"]  # source schema untouched
    assert parent.steps and any(step.get("tool") == "delegate_accept" for step in parent.steps)
    assert not any(name.startswith("delegate_") for name, _ in generic_calls)

    receipt = runner.get_child_acceptance(parent_id, child_id)
    assert receipt is not None
    assert receipt.decision.value == "accepted"
    assert receipt.criteria_met == ("Includes source-backed findings",)


def test_child_cannot_use_delegation_even_when_model_emits_hidden_tool_call(tmp_path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()
    child_tools_seen: list[set[str]] = []

    def parent_brain(messages, system="", tools=None):
        parent_entered.set()
        parent_release.wait(timeout=5)
        return {"text": "Parent complete.", "tool_calls": []}

    parent_id = runner.start_mission(
        "Parent mission",
        parent_brain,
        lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
    )
    assert parent_entered.wait(timeout=2)

    calls = {"count": 0}

    def child_brain(messages, system="", tools=None):
        child_tools_seen.append(_tool_names(tools))
        calls["count"] += 1
        if calls["count"] == 1:
            return {
                "text": "Attempt a forbidden recursive delegation.",
                "tool_calls": [{
                    "name": "delegate_start",
                    "args": {
                        "agent_id": "researcher",
                        "objective": "Recursive child task",
                    },
                }],
            }
        return {"text": "The tool was denied.", "tool_calls": []}

    contract = build_task_contract(
        task_id="task-no-recursion",
        parent_mission_id=parent_id,
        agent_id="researcher",
        objective="Try a recursive child task",
    )
    child_id = runner.start_child_mission(
        parent_id,
        contract,
        brain=child_brain,
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
    )
    child = runner.wait(child_id, timeout=4)
    assert child is not None and child.state == MissionState.DONE
    assert child_tools_seen
    assert not any(name.startswith("delegate_") for name in child_tools_seen[0])
    assert any(
        step.get("tool") == "delegate_start"
        and "outside" in str(step.get("error") or "")
        for step in child.steps
    )
    assert child.child_mission_ids == []

    parent_release.set()
    assert runner.wait(parent_id, timeout=4).state == MissionState.DONE


def test_delegation_start_rejects_model_supplied_parent_identity(tmp_path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots")
    turns = {"count": 0}
    seen_tools: list[set[str]] = []

    def brain(messages, system="", tools=None):
        seen_tools.append(_tool_names(tools))
        turns["count"] += 1
        if turns["count"] == 1:
            return {
                "text": "Try to spoof the parent identity.",
                "tool_calls": [{
                    "name": "delegate_start",
                    "args": {
                        "parent_mission_id": "attacker-chosen-parent",
                        "agent_id": "researcher",
                        "objective": "Do not accept caller ownership.",
                    },
                }],
            }
        return {"text": "Rejected invalid delegation arguments.", "tool_calls": []}

    parent_id = runner.start_mission(
        "Parent task",
        brain,
        lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
        max_steps=3,
    )
    parent = runner.wait(parent_id, timeout=4)
    assert parent is not None and parent.state == MissionState.DONE
    assert parent.child_mission_ids == []
    assert seen_tools and "delegate_start" in seen_tools[0]
    assert "unknown argument" in str(parent.steps[0].get("error") or "")


def test_hermes_bridge_brain_does_not_receive_unsupported_delegation_tools(tmp_path):
    class HermesBridgeBrain:
        class Config:
            mode = "hermes"

        config = Config()

        def __init__(self):
            self.tools_seen = []

        def chat(self, messages, *, tools=None, system=""):
            self.tools_seen.append(_tool_names(tools))
            return {"text": "", "tool_calls": [], "delegate": True}

    brain = HermesBridgeBrain()
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots")
    mission_id = runner.start_mission(
        "Bridge-mode mission",
        brain,
        lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
        max_steps=1,
    )
    mission = runner.wait(mission_id, timeout=4)
    assert mission is not None and mission.state == MissionState.FAILED
    assert "Hermes Bridge" in mission.error
    assert brain.tools_seen
    assert not any(name.startswith("delegate_") for name in brain.tools_seen[0])


def test_parent_delegation_tool_rejects_foreign_child_ids(tmp_path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_a_entered, parent_a_release = threading.Event(), threading.Event()
    parent_b_entered, parent_b_release = threading.Event(), threading.Event()

    def waiting_brain(entered, release):
        def brain(messages, system="", tools=None):
            entered.set()
            release.wait(timeout=5)
            return {"text": "Parent complete.", "tool_calls": []}
        return brain

    parent_a = runner.start_mission(
        "Parent A",
        waiting_brain(parent_a_entered, parent_a_release),
        lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
    )
    parent_b = runner.start_mission(
        "Parent B",
        waiting_brain(parent_b_entered, parent_b_release),
        lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
    )
    assert parent_a_entered.wait(timeout=2)
    assert parent_b_entered.wait(timeout=2)

    child = runner.start_child_mission(
        parent_a,
        build_task_contract(
            task_id="task-foreign-child",
            parent_mission_id=parent_a,
            agent_id="researcher",
            objective="Complete a small research task",
        ),
        brain=lambda *_args, **_kwargs: {"text": "Child result.", "tool_calls": []},
        tool_executor=lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
    )
    assert runner.wait(child, timeout=3).state == MissionState.DONE
    parent_record = runner.get_mission(parent_b)

    try:
        with pytest.raises(ValueError, match="direct child"):
            runner._dispatch_delegation_tool(
                parent_record,
                "delegate_read_result",
                {"child_mission_id": child},
                brain=lambda *_args, **_kwargs: {"text": "", "tool_calls": []},
                tool_executor=lambda *_args, **_kwargs: {"ok": True},
                skill_loader=None,
                bus=None,
                approval_queue=None,
                verifier=None,
                tools=_base_tools(),
                allowed_tools=None,
                allowed_tool_actions=None,
            )
    finally:
        parent_a_release.set()
        parent_b_release.set()
        assert runner.wait(parent_a, timeout=3).state == MissionState.DONE
        assert runner.wait(parent_b, timeout=3).state == MissionState.DONE


def test_delegate_start_caps_child_timeout_to_parent_deadline(tmp_path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    parent_entered, parent_release = threading.Event(), threading.Event()

    def parent_brain(messages, system="", tools=None):
        parent_entered.set()
        parent_release.wait(timeout=5)
        return {"text": "Parent complete.", "tool_calls": []}

    parent_id = runner.start_mission(
        "Parent deadline test",
        parent_brain,
        lambda *_args, **_kwargs: {"ok": True},
        tools=_base_tools(),
    )
    assert parent_entered.wait(timeout=2)
    parent = runner.get_mission(parent_id)
    parent._deadline_monotonic = time.monotonic() + 30.5

    child_brain = lambda *_args, **_kwargs: {"text": "Child finished.", "tool_calls": []}
    try:
        result = runner._dispatch_delegation_tool(
            parent,
            "delegate_start",
            {
                "agent_id": "researcher",
                "objective": "Finish within the parent's remaining deadline",
                "timeout_seconds": 300,
            },
            brain=child_brain,
            tool_executor=lambda *_args, **_kwargs: {"ok": True},
            skill_loader=None,
            bus=None,
            approval_queue=None,
            verifier=None,
            tools=_base_tools(),
            allowed_tools=None,
            allowed_tool_actions=None,
        )
        child = runner.get_mission(result["child_mission_id"])
        assert child is not None
        assert 1 <= child.timeout_seconds <= 30
        # Parent completion is intentionally blocked while a child worker remains active.
        child_terminal = runner.wait(child.id, timeout=5)
        assert child_terminal is not None and child_terminal.state == MissionState.DONE
    finally:
        parent_release.set()
        parent_terminal = runner.wait(parent_id, timeout=3)
        assert parent_terminal.state == MissionState.DONE, parent_terminal.error
