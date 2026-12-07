"""Wave 1 Task 1 tests: gemma purge, metadata-driven zero-drift policy, and live self-manifest."""

from pathlib import Path
import hark_core
from hark.llm.models import BUILTIN_MODELS, SUBSYSTEM_BINDINGS
from hark.tools.self_inspect import build_live_self_manifest


def test_gemma_4_31b_purged_from_models_and_ladders():
    ids = {m.id for m in BUILTIN_MODELS}
    assert "gemma-4-31b-it" not in ids
    for ladder in SUBSYSTEM_BINDINGS.values():
        assert "gemma-4-31b-it" not in ladder


def test_system_instruction_zero_drift_no_dead_hermes_tools():
    settings = hark_core.load_settings()
    prompt = hark_core.build_system_instruction(settings, persona="mika", context={})
    for forbidden in ("read_thread", "ask_hermes", "list_mcp_tools", "use_mcp_tool"):
        assert forbidden not in prompt
    active_names = {t["declaration"]["name"] for t in hark_core.tool_catalog(settings)}
    for name in ("files", "shell", "screen", "act", "mission"):
        if name in active_names:
            assert name in prompt


def test_live_self_manifest_compact_and_lists_workspace(tmp_path: Path):
    (tmp_path / "memcore").mkdir()
    (tmp_path / "hark").mkdir()
    (tmp_path / ".hidden").mkdir()
    text = build_live_self_manifest(
        {"persona": "mika", "primary_language": "th", "brain_mode": "openai_compat", "brain_model": "Codebuddy"},
        workspace_root=tmp_path,
        pool_summary={"available": 9, "keys": 10},
        incidents=[{"tool": "browser", "error": "open needs an http(s) url.", "count": 8}],
        browser_backend="bsk_live",
    )
    assert len(text) <= 880
    assert "memcore" in text and "hark" in text and ".hidden" not in text
    assert "9/10" in text and "bsk_live" in text and "browser" in text
