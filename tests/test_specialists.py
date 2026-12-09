from __future__ import annotations

import json
from pathlib import Path

import pytest

from hark.agent import MissionRunner, MissionState
from hark.agent.specialists import get_agent, list_agents, route_agent, restrict_tool_parameters


def test_specialist_registry_has_unique_stable_ids_and_public_contracts():
    agents = list_agents()
    ids = [agent["id"] for agent in agents]

    assert len(ids) >= 6
    assert len(ids) == len(set(ids))
    assert {"generalist", "researcher", "architect", "implementer", "tester", "security", "reviewer"} <= set(ids)
    assert all(agent["name"] and agent["description"] for agent in agents)
    assert all("system_prompt" not in agent for agent in agents)


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("Research and compare three memory frameworks", "researcher"),
        ("ออกแบบสถาปัตยกรรม multi-agent", "architect"),
        ("Implement the agent registry and routing", "implementer"),
        ("Write regression tests and verify CI", "tester"),
        ("Audit permissions and credential exposure", "security"),
        ("Review this pull request for regressions", "reviewer"),
    ],
)
def test_router_selects_specialist_for_clear_task_intent(goal: str, expected: str):
    assert route_agent(goal).id == expected


def test_router_falls_back_to_generalist_when_intent_is_ambiguous():
    assert route_agent("ช่วยคิดเรื่องนี้หน่อย").id == "generalist"


def test_router_does_not_match_short_english_trigger_inside_another_word():
    assert route_agent("Create a specialist agent profile").id == "implementer"


def test_explicit_agent_selection_overrides_automatic_routing():
    assert route_agent("Research the topic", requested_id="architect").id == "architect"


def test_unknown_explicit_agent_is_rejected():
    with pytest.raises(ValueError, match="Unknown specialist"):
        route_agent("Build something", requested_id="does-not-exist")



def test_tool_schema_action_filter_is_narrow_and_does_not_mutate_registry_schema():
    original = {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["list", "read", "write", "undo"]},
            "path": {"type": "STRING"},
        },
    }

    filtered = restrict_tool_parameters(original, frozenset({"list", "read"}))

    assert filtered["properties"]["action"]["enum"] == ["list", "read"]
    assert original["properties"]["action"]["enum"] == ["list", "read", "write", "undo"]



def test_read_only_specialists_receive_only_read_file_actions():
    mutating_tools = {"edit_line", "undo_edit", "act", "forge", "evolve"}
    for agent_id in ("researcher", "architect", "tester", "security", "reviewer", "verifier"):
        agent = get_agent(agent_id)
        assert agent is not None
        assert agent.allowed_tools is not None
        assert not (set(agent.allowed_tools) & mutating_tools)
        action_scopes = dict(agent.allowed_tool_actions)
        assert action_scopes["files"] == frozenset({"list", "find", "read", "grep"})


def test_implementer_tools_remain_allowlisted_and_write_actions_stay_gated():
    agent = get_agent("implementer")
    assert agent is not None
    assert {"files", "shell"} <= set(agent.allowed_tools or ())
    file_actions = dict(agent.allowed_tool_actions)["files"]
    assert {"list", "find", "read", "grep", "write"} <= set(file_actions)
    assert "undo" not in file_actions
    assert {"files", "shell"} <= set(agent.approval_gated_tools)


def test_mission_runner_blocks_tools_outside_selected_specialist_scope(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    dispatched: list[str] = []
    prompts: list[str] = []

    def brain(messages, system="", tools=None):
        prompts.append(system)
        tool_messages = [item for item in messages if item.get("role") == "tool"]
        if not tool_messages:
            return {"text": "Attempt to edit a file", "tool_calls": [
                {"name": "edit_line", "args": {"path": "notes.txt", "new": "unsafe"}},
            ]}
        return {"text": "The requested tool was blocked by the specialist scope.", "tool_calls": []}

    def executor(name, args, **_kwargs):
        dispatched.append(name)
        return {"ok": True}

    mission_id = runner.start_mission(
        "Research this topic",
        brain,
        executor,
        agent_id="researcher",
        system_prompt="You are the Research Specialist. Read-only research only.",
        allowed_tools=frozenset({"ask_web", "read_file", "grep_project"}),
        tools=[{"name": "ask_web"}, {"name": "edit_line"}],
    )
    record = runner.wait(mission_id, timeout=3)

    assert record is not None
    assert record.state == MissionState.DONE
    assert record.agent_id == "researcher"
    assert dispatched == []
    assert record.steps[0]["output"]["code"] == "agent_tool_not_allowed"
    assert "outside the researcher tool scope" in record.steps[0]["output"]["error"]
    assert "Research Specialist" in prompts[0]
    assert "never override" in prompts[0].lower()


def test_mission_runner_persists_agent_identity_across_restart(tmp_path: Path):
    journal = tmp_path / "missions.sqlite3"
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=journal, restore_on_init=False)

    def brain(_messages, system="", tools=None):
        return {"text": "Research complete.", "tool_calls": []}

    mission_id = runner.start_mission(
        "Research the docs",
        brain,
        lambda _name, _args: {"ok": True},
        agent_id="researcher",
        system_prompt="Research role.",
        allowed_tools=frozenset({"ask_web"}),
    )
    record = runner.wait(mission_id, timeout=3)
    assert record is not None and record.state == MissionState.DONE

    restored = MissionRunner(
        snapshot_root=tmp_path / "snapshots",
        journal_path=journal,
        restore_on_init=True,
    )
    restored_record = restored.get_mission(mission_id)
    assert restored_record is not None
    assert restored_record.agent_id == "researcher"
    assert restored_record.to_dict()["agent_id"] == "researcher"


def test_mission_runner_blocks_disallowed_action_on_an_allowed_tool(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snapshots", journal_path=tmp_path / "missions.sqlite3")
    dispatched: list[str] = []

    def brain(messages, system="", tools=None):
        tool_messages = [item for item in messages if item.get("role") == "tool"]
        if not tool_messages:
            return {"text": "Attempt to undo a file", "tool_calls": [
                {"name": "files", "args": {"action": "undo", "path": "notes.txt"}},
            ]}
        return {"text": "The undo action was blocked.", "tool_calls": []}

    def executor(name, args, **_kwargs):
        dispatched.append(name)
        return {"ok": True}

    mission_id = runner.start_mission(
        "Verify this workspace without changing files",
        brain,
        executor,
        agent_id="tester",
        system_prompt="Testing specialist. Read-only verification.",
        allowed_tools=frozenset({"files", "shell"}),
        allowed_tool_actions={"files": frozenset({"list", "find", "read", "grep"})},
    )
    record = runner.wait(mission_id, timeout=3)

    assert record is not None
    assert record.state == MissionState.DONE
    assert dispatched == []
    assert record.steps[0]["output"]["code"] == "agent_tool_not_allowed"
    assert "files.undo" in record.steps[0]["output"]["error"]
