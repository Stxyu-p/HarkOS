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


# ── A2: voice specialist pin (Task 9) ──────────────────────────────────────────
# The live voice model must be able to pin a specialist by stable ID.
# Backend `route_agent(..., requested_id=...)` already supports this; the
# gap is the voice surface: the `mission` ToolSpec must advertise `agent_id`,
# `v3_mission` must forward it, and the system policy must tell the model to
# use it when the user names a specialist. Unknown IDs must fail as a tool
# error the model can report, not crash the dispatcher.

def _mission_declaration(core):
    tools = {t["declaration"]["name"]: t["declaration"] for t in core.tool_catalog(core.load_settings())}
    return tools["mission"]


def test_mission_tool_advertises_agent_id_enum(home, core):
    decl = _mission_declaration(core)
    props = decl["parameters"]["properties"]
    assert "agent_id" in props
    enum = props["agent_id"].get("enum") or []
    assert {"generalist", "researcher", "architect", "implementer",
            "tester", "security", "reviewer", "verifier"} <= set(enum)


def test_voice_mission_start_pins_named_specialist(home, core, monkeypatch):
    from hark.agent.specialists import route_agent

    seen = {}

    class _Rec:
        agent_id = "architect"

        def to_dict(self):
            return {"id": "m-pin", "agent_id": self.agent_id}

    class _Runner:
        def get_mission(self, mid):
            return _Rec()

    def fake_start_mission(goal, *, max_steps=None, agent_id=None, **_kw):
        seen["goal"] = goal
        seen["agent_id"] = agent_id
        # Prove the requested ID actually routes through the real router.
        seen["routed"] = route_agent(goal, requested_id=agent_id).id
        return "m-pin"

    monkeypatch.setattr(core, "start_mission", fake_start_mission)
    monkeypatch.setattr(core.MISSION_RUNNER, "get_mission", _Runner().get_mission)

    out = core.run_server_tool(
        "mission",
        {"action": "start", "goal": "Research the topic", "agent_id": "architect"},
        {},
    )
    assert out.get("status") == "started", out
    assert seen["agent_id"] == "architect"
    assert seen["routed"] == "architect"
    assert out["mission"]["agent_id"] == "architect"


def test_voice_mission_start_unknown_specialist_is_tool_error(home, core, monkeypatch):
    def fake_start_mission(goal, *, max_steps=None, agent_id=None, **_kw):
        from hark.agent.specialists import route_agent
        route_agent(goal, requested_id=agent_id)  # raises ValueError like core.start_mission
        return "m-never"

    monkeypatch.setattr(core, "start_mission", fake_start_mission)
    out = core.run_server_tool(
        "mission",
        {"action": "start", "goal": "Build something", "agent_id": "does-not-exist"},
        {},
    )
    assert "error" in out
    assert "does-not-exist" in str(out["error"]) or "Unknown specialist" in str(out["error"])


def test_voice_mission_start_without_agent_id_still_auto_routes(home, core, monkeypatch):
    seen = {}

    class _Rec:
        def to_dict(self):
            return {"id": "m-auto"}

    def fake_start_mission(goal, *, max_steps=None, agent_id=None, **_kw):
        seen["agent_id"] = agent_id
        return "m-auto"

    monkeypatch.setattr(core, "start_mission", fake_start_mission)
    monkeypatch.setattr(core.MISSION_RUNNER, "get_mission", lambda mid: _Rec())

    out = core.run_server_tool(
        "mission", {"action": "start", "goal": "Research the topic"}, {}
    )
    assert out.get("status") == "started", out
    assert seen["agent_id"] is None


def test_system_policy_tells_voice_model_how_to_pin_specialist(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="concise", context={})
    assert "agent_id" in text
    assert "researcher" in text and "architect" in text and "tester" in text
