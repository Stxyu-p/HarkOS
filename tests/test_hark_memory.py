"""Regression tests for HARK's MemCore adapter isolation and provisioning."""

from __future__ import annotations

import subprocess
from pathlib import Path

import hark_memory


class FakeCore:
    def __init__(self, runner=None):
        self.calls = []
        self.runner = runner or (lambda *args: subprocess.CompletedProcess(args, 0, "ok", ""))
        self.settings = {"memory_project": "default"}

    def load_settings(self):
        return dict(self.settings)

    def _memcore_cli(self, *args):
        self.calls.append(args)
        return self.runner(*args)

    def _home(self):
        return Path("/nonexistent-hark-test-home")

    def _host(self):
        return type("Host", (), {"is_standalone": lambda self: True})()

    def effective_memory_provider(self, _settings=None):
        return "memcore"

    def _clip(self, text, limit=240):
        return str(text or "")[:limit]


def setup_function():
    hark_memory._READY_PROJECTS.clear()
    hark_memory._MEMCORE_CACHE.clear()


def test_memcore_search_scopes_cache_by_agent_and_passes_explicit_identity(monkeypatch):
    core = FakeCore(lambda *args: subprocess.CompletedProcess(
        args, 0, f"result-for-{args[args.index('--agent') + 1]}\n", ""
    ))
    monkeypatch.setattr(hark_memory, "_core", lambda: core)
    monkeypatch.setenv("MEMCORE_AGENT", "agent-a")

    first = hark_memory.memcore_search("same query", project="shared")
    monkeypatch.setenv("MEMCORE_AGENT", "agent-b")
    second = hark_memory.memcore_search("same query", project="shared")

    assert first == ["result-for-agent-a"]
    assert second == ["result-for-agent-b"]
    searches = [call for call in core.calls if call and call[0] == "search"]
    assert len(searches) == 2
    assert all("--agent" in call for call in searches)


def test_memcore_search_scopes_cache_by_limit(monkeypatch):
    core = FakeCore(lambda *args: subprocess.CompletedProcess(args, 0, "one\ntwo\nthree\n", ""))
    monkeypatch.setattr(hark_memory, "_core", lambda: core)
    monkeypatch.setenv("MEMCORE_AGENT", "hark")

    two = hark_memory.memcore_search("query", limit=2, project="p")
    three = hark_memory.memcore_search("query", limit=3, project="p")

    assert two == ["one", "two"]
    assert three == ["one", "two", "three"]
    assert len([call for call in core.calls if call and call[0] == "search"]) == 2


def test_ensure_project_retries_after_project_creation_failure(monkeypatch):
    attempts = {"project": 0}
    core = FakeCore()

    def runner(*args):
        if args[:2] == ("project", "add"):
            attempts["project"] += 1
            if attempts["project"] == 1:
                return subprocess.CompletedProcess(args, 1, "", "temporary failure")
        return subprocess.CompletedProcess(args, 0, "ok", "")

    core.runner = runner
    monkeypatch.setattr(hark_memory, "_core", lambda: core)
    monkeypatch.setenv("MEMCORE_AGENT", "hark-agent")

    assert hark_memory.ensure_project("workspace") is False
    assert hark_memory.ensure_project("workspace") is True
    assert attempts["project"] == 2
    assert ("agent", "add", "hark-agent") in core.calls
    assert ("member", "add", "workspace", "hark-agent") in core.calls


def test_ensure_project_retries_when_membership_creation_fails(monkeypatch):
    attempts = {"member": 0}
    core = FakeCore()

    def runner(*args):
        if args[:2] == ("member", "add"):
            attempts["member"] += 1
            if attempts["member"] == 1:
                return subprocess.CompletedProcess(args, 1, "", "temporary failure")
        return subprocess.CompletedProcess(args, 0, "ok", "")

    core.runner = runner
    monkeypatch.setattr(hark_memory, "_core", lambda: core)
    monkeypatch.setenv("MEMCORE_AGENT", "hark-agent")

    assert hark_memory.ensure_project("workspace") is False
    assert hark_memory.ensure_project("workspace") is True
    assert attempts["member"] == 2


def test_remember_passes_explicit_agent(monkeypatch):
    core = FakeCore()
    core.settings["memory_project"] = "workspace"
    monkeypatch.setattr(hark_memory, "_core", lambda: core)
    monkeypatch.setenv("MEMCORE_AGENT", "hark-agent")

    result = hark_memory.remember("A durable fact", "fact")

    assert result["status"] == "saved"
    remember_call = next(call for call in core.calls if call and call[0] == "remember")
    assert remember_call[remember_call.index("--agent") + 1] == "hark-agent"


def test_memcore_search_uses_explicit_store_binding(monkeypatch):
    core = FakeCore(lambda *args: subprocess.CompletedProcess(args, 0, "result\n", ""))
    monkeypatch.setattr(hark_memory, "_core", lambda: core)
    monkeypatch.setenv("MEMCORE_AGENT", "hark-agent")
    monkeypatch.setenv("MEMCORE_DB", "~/isolated/memory.db")

    assert hark_memory.memcore_search("query", project="p") == ["result"]

    call = next(call for call in core.calls if call and "search" in call)
    assert call[:3] == ("--db", str(Path("~/isolated/memory.db").expanduser().resolve()), "search")


def test_active_memory_provider_autodetects_memcore_binary(monkeypatch):
    monkeypatch.setattr(hark_memory.shutil, "which", lambda name: "/usr/local/bin/memcore" if name == "memcore" else None)
    assert hark_memory.active_memory_provider_name() == "memcore"
    monkeypatch.setattr(hark_memory.shutil, "which", lambda _name: None)
    assert hark_memory.active_memory_provider_name() == ""


def test_remember_falls_back_to_native_memory_file(tmp_path, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir(parents=True)

    class NativeCore(FakeCore):
        def _home(self):
            return home

        def effective_memory_provider(self, _settings=None):
            return "native"

    core = NativeCore()
    monkeypatch.setattr(hark_memory, "_core", lambda: core)
    monkeypatch.setattr(hark_memory, "_CORE_REF", core)

    out = hark_memory.remember("ชอบกาแฟดำไม่ใส่น้ำตาล", "preference")
    assert out["status"] == "saved"
    assert out["provider"] == "native"
    hits = hark_memory.builtin_memory("กาแฟดำ")
    assert any("ชอบกาแฟดำไม่ใส่น้ำตาล" in h for h in hits)

