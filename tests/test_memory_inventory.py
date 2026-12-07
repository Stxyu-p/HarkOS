from __future__ import annotations

import json
from pathlib import Path

import pytest

import hark_memory


class _Host:
    def is_standalone(self):
        return False


class _Core:
    def __init__(self, home: Path, provider: str = "native", journal: bool = True):
        self.home = home
        self.provider = provider
        self.settings = {
            "memory_provider": provider,
            "memory_project": "default",
            "journal_project": "hark-calls",
            "call_journal": journal,
        }

    def _home(self):
        return self.home

    def _host(self):
        return _Host()

    def load_settings(self):
        return dict(self.settings)

    def effective_memory_provider(self):
        return self.provider

    def _active_memory_provider_name(self):
        return self.provider


def _inventory(tmp_path, monkeypatch, provider="native", memcore="/usr/bin/memcore"):
    home = tmp_path / "profile"
    (home / "memories").mkdir(parents=True)
    (home / "hark").mkdir()
    monkeypatch.setattr(hark_memory, "_CORE_REF", _Core(home, provider=provider))
    monkeypatch.setattr(hark_memory.shutil, "which", lambda name: memcore if name == "memcore" else None)
    return home, hark_memory.memory_inventory()


def test_inventory_reports_hark_owned_files_without_reading_content(tmp_path, monkeypatch):
    home, result = _inventory(tmp_path, monkeypatch)
    (home / "memories" / "MEMORY.md").write_text("private memory text", encoding="utf-8")
    (home / "hark" / "sessions.jsonl").write_text('{"summary":"private call"}\n', encoding="utf-8")
    (home / "hark" / "events.jsonl").write_text('{"event":"tool.end"}\n', encoding="utf-8")

    result = hark_memory.memory_inventory()
    stores = {item["id"]: item for item in result["stores"]}

    assert stores["hermes-native"]["status"] == "present"
    assert stores["hark-continuity"]["retention"] == {
        "policy": "max_items",
        "max_items": 200,
        "expires_after_days": None,
    }
    assert stores["hark-continuity"]["hark_capabilities"]["export"] is True
    assert stores["hark-continuity"]["hark_capabilities"]["delete"] is True
    assert stores["hark-events"]["hark_capabilities"]["delete"] is True
    serialized = json.dumps(result)
    assert "private memory text" not in serialized
    assert "private call" not in serialized


def test_inventory_does_not_claim_external_provider_mutation_support(tmp_path, monkeypatch):
    _, result = _inventory(tmp_path, monkeypatch, provider="openviking")
    store = next(item for item in result["stores"] if item["id"] == "external-provider:openviking")

    assert store["provider"] == "openviking"
    assert store["provider_capabilities"] == "unknown"
    assert store["hark_capabilities"]["read"] == "delegated"
    assert store["hark_capabilities"]["delete"] is False
    assert store["hark_capabilities"]["forget"] is False


def test_inventory_marks_memcore_unavailable_without_cli(tmp_path, monkeypatch):
    _, result = _inventory(tmp_path, monkeypatch, provider="memcore", memcore=None)
    store = next(item for item in result["stores"] if item["id"] == "memcore")

    assert store["status"] == "cli_missing"
    assert store["hark_capabilities"]["search"] is False
    assert store["hark_capabilities"]["remember"] is False


def test_inventory_reports_journal_destination_even_when_memcore_cli_is_missing(tmp_path, monkeypatch):
    _, result = _inventory(tmp_path, monkeypatch, provider="native", memcore=None)
    store = next(item for item in result["stores"] if item["id"] == "memcore")

    assert store["status"] == "cli_missing"
    assert store["namespaces"]["journal_project"] == "hark-calls"
    assert store["hark_capabilities"]["journal_write"] is False


def test_inventory_marks_symlinked_local_store_as_blocked(tmp_path, monkeypatch):
    home, _ = _inventory(tmp_path, monkeypatch)
    target = tmp_path / "outside.jsonl"
    target.write_text('{"summary":"outside"}\n', encoding="utf-8")
    try:
        (home / "hark" / "sessions.jsonl").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")

    result = hark_memory.memory_inventory()
    store = next(item for item in result["stores"] if item["id"] == "hark-continuity")

    assert store["status"] == "blocked_symlink"
    assert store["artifacts"][0]["size_bytes"] is None
    assert store["hark_capabilities"]["delete"] is False
    assert store["hark_capabilities"]["export"] is False
