"""A1 (Task 9): create a Forge item by voice from a plain instruction.

``ForgeEvolver.synthesize_with_brain`` already drafts + verifies a Forge item
from a BrainClient reply, but ``v3_forge`` refuses a create/update that carries
only ``instruction`` ("Provide structured spec in params ..."). The voice path
must fall back to brain synthesis instead of dead-ending: an instruction-only
create asks the configured brain for a draft, and the draft still goes through
the same verify-before-activate gate as a hand-written spec.

No live model is called in tests: the brain is injected through the tool
context (``ctx["forge_brain"]``), falling back to ``core.get_brain_client()``.
"""
from __future__ import annotations

import json
from pathlib import Path

from hark.forge.store import ForgeStore


def _valid_routine_json(**over):
    item = {
        "id": "open_workspace",
        "kind": "routine",
        "name": "Open workspace",
        "description": "Open the daily workspace apps.",
        "triggers": ["open workspace"],
        "spec": {"steps": [{"tool": "act", "args": {"action": "open", "target": "notepad"}}]},
        "smoke_input": {},
    }
    item.update(over)
    return json.dumps(item)


class _FakeBrain:
    """Minimal BrainClient stand-in: chat(messages, system=..., max_tokens=...)."""

    def __init__(self, text):
        self.text = text
        self.calls = []

    def chat(self, messages, system="", max_tokens=0):
        self.calls.append({"messages": messages, "system": system, "max_tokens": max_tokens})
        return {"text": self.text}


def _store(tmp_path: Path) -> ForgeStore:
    return ForgeStore(base_dir=tmp_path / "forge")


def test_forge_create_from_instruction_synthesizes_and_saves(tmp_path):
    import hark_tools

    store = _store(tmp_path)
    brain = _FakeBrain(_valid_routine_json())
    out = hark_tools.v3_forge(
        {"action": "create", "kind": "routine",
         "instruction": "สร้าง routine เปิด notepad ให้หน่อย"},
        {"forge_store": store, "forge_brain": brain},
    )
    assert out.get("ok") is True, out
    assert out.get("status") == "created", out
    saved = store.get_item("open_workspace")
    assert saved is not None and saved["kind"] == "routine"
    assert brain.calls and "notepad" in brain.calls[0]["messages"][0]["content"]


def test_forge_create_from_instruction_rejects_invalid_draft(tmp_path):
    import hark_tools

    store = _store(tmp_path)
    # Routine calling a forbidden tool must still die at verify-before-activate,
    # even when the draft came from the brain.
    brain = _FakeBrain(_valid_routine_json(spec={"steps": [{"tool": "self_inspect", "args": {}}]}))
    out = hark_tools.v3_forge(
        {"action": "create", "kind": "routine", "instruction": "bad routine"},
        {"forge_store": store, "forge_brain": brain},
    )
    assert out.get("ok") is False, out
    assert "Verify-Before-Activate" in str(out.get("error") or ""), out
    assert store.get_item("open_workspace") is None


def test_forge_create_from_instruction_without_brain_errors_loudly(tmp_path, core, monkeypatch):
    import hark_tools

    store = _store(tmp_path)
    # No injected brain and the configured factory also yields none: the error
    # must say so instead of silently saving an empty/spec-less item.
    monkeypatch.setattr(core, "get_brain_client", lambda *a, **k: None)
    out = hark_tools.v3_forge(
        {"action": "create", "kind": "routine", "instruction": "สร้าง routine อะไรสักอย่าง"},
        {"forge_store": store},
    )
    assert out.get("ok") is False or "error" in out, out
    assert "brain" in str(out.get("error") or "").lower(), out
    assert store.list_items(kind="routine") == [] or all(
        i["id"] != "open_workspace" for i in store.list_items(kind="routine"))


def test_forge_create_with_explicit_spec_never_calls_brain(tmp_path):
    import hark_tools

    store = _store(tmp_path)
    brain = _FakeBrain(_valid_routine_json(id="should_not_be_used"))
    spec = json.loads(_valid_routine_json(id="manual_routine"))
    out = hark_tools.v3_forge(
        {"action": "create", "kind": "routine", "params": json.dumps(spec),
         "instruction": "ignored because spec is present"},
        {"forge_store": store, "forge_brain": brain},
    )
    assert out.get("ok") is True, out
    assert store.get_item("manual_routine") is not None
    assert brain.calls == []


def test_forge_create_reads_instruction_from_params_json(tmp_path):
    import hark_tools

    store = _store(tmp_path)
    brain = _FakeBrain(_valid_routine_json(id="voice_from_params"))
    out = hark_tools.v3_forge(
        {"action": "create", "kind": "routine", "params": json.dumps({"instruction": "สร้าง routine เปิด notepad"})},
        {"forge_store": store, "forge_brain": brain},
    )
    assert out.get("ok") is True, out
    assert store.get_item("voice_from_params") is not None
    assert brain.calls

