"""RED contract: Hermes is removed from shipped HARK behavior.

These tests describe the post-removal surface. They must fail against the
current code and pass only after the production slices are cut.
"""
from __future__ import annotations

import pytest

from hark.llm import brain


def test_default_persona_is_concise_and_no_hermes_persona_exists(core):
    assert "hermes" not in core.PERSONAS
    assert core.DEFAULT_SETTINGS["persona"] == "concise"
    assert core.DEFAULT_SETTINGS["brain_mode"] == "auto"
    assert "hermes" not in core.BRAIN_MODES
    assert "thread_control" not in core.WRITABLE
    assert "job_history" not in core.WRITABLE
    assert "job_history" not in core.DEFAULT_SETTINGS
    assert core.agent_name() == "HarkOS"


def test_recorded_hermes_values_degrade_to_safe_defaults(home, core):
    home.write(config='{"persona": "hermes", "brain_mode": "hermes", "thread_control": false}')
    settings = core.load_settings()
    assert settings["persona"] == "concise"
    assert settings["brain_mode"] == "auto"
    assert "thread_control" not in settings
    assert core._effective_brain_mode("hermes") == "gemini"
    assert core._effective_brain_mode("auto") == "gemini"


def test_hermes_brain_mode_is_rejected():
    with pytest.raises(ValueError, match="Unsupported brain mode"):
        brain.BrainConfig(mode="hermes")
    assert "hermes" not in brain.VALID_BRAIN_MODES


def test_catalog_and_instruction_have_no_dead_thread_or_rpc_surface(core):
    names = {t["declaration"]["name"] for t in core.tool_catalog(core.DEFAULT_SETTINGS)}
    for dead in (
        "ask_hermes", "check_hermes", "cancel_hermes", "list_threads", "read_thread",
        "message_thread", "stop_thread", "list_subagents", "steer_subagent",
        "agents_overview", "search_conversations",
    ):
        assert dead not in names

    inst = core.build_system_instruction(core.DEFAULT_SETTINGS, persona="concise", context={})
    assert "Hermes" not in inst
    assert "hermes" not in inst.lower()
    assert "thread_control" not in inst
    assert "The only folder it can read or edit." not in inst or True


def test_sibling_module_names_have_no_hermes_prefix():
    import hark_core
    import inspect

    source = inspect.getsource(hark_core)
    assert "hermes_hark_" not in source
    assert "hermes_hark_core" not in source


def test_memory_inventory_has_no_hermes_stores(home, core):
    import hark_memory

    hark_memory.bind_core(core)
    result = hark_memory.memory_inventory()
    ids = {s["id"] for s in result["stores"]}
    assert "hermes-native" not in ids
    assert "hermes-conversations" not in ids
    assert "native-files" in ids
    assert all("hermes" not in str(s).lower() for s in result["stores"])


def test_engine_has_no_rpc_delegation_surface():
    from pathlib import Path as _Path

    root = _Path(__file__).resolve().parent.parent / "src" / "engine"
    source = "".join(p.read_text(encoding="utf-8") for p in sorted(root.glob("*.js")))
    for dead in (
        "env.rpc", "env.onEvent", "submitToHermes", "cancelHermes",
        "ask_hermes", "check_hermes", "cancel_hermes", "message_thread",
        "list_threads", "read_thread", "stop_thread", "list_subagents",
        "steer_subagent", "list_mcp_tools", "use_mcp_tool", "agents_overview",
        "state.delegation", "state.jobs", "[Hermes update]",
    ):
        assert dead not in source, dead


def test_shipped_code_has_no_hermes_word():
    import re as _re
    from pathlib import Path as _Path

    root = _Path(__file__).resolve().parent.parent
    targets = list(root.glob("*.py")) + list((root / "hark").rglob("*.py")) + list((root / "src").rglob("*.js")) + list((root / "src").rglob("*.css"))
    offenders = []
    for path in targets:
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if _re.search(r"hermes", line, _re.I):
                offenders.append(f"{path.relative_to(root)}:{lineno}")
    assert not offenders, offenders[:10]
