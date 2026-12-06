"""Every server tool call must pass one middleware chain, not the bare handler."""

from __future__ import annotations


def test_every_server_tool_call_goes_through_the_pipeline(home, core, monkeypatch):
    tools = core._tools()
    seen: list[str] = []

    class Spy:
        def execute(self, name, args=None, ctx=None):
            seen.append(name)
            return {"spied": name}

    monkeypatch.setattr(tools.REGISTRY, "_pipeline", Spy())

    out = core.run_server_tool("read_file", {"path": "a.txt"})

    assert seen == ["read_file"], "the handler must not be reachable without the pipeline"
    assert out == {"spied": "read_file"}


def test_the_secret_guard_runs_before_the_handler(home, core, monkeypatch):
    root = home.path / "proj"
    root.mkdir()
    (root / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    out = core.run_server_tool("read_file", {"path": ".env"})

    assert out.get("code") == "secret_blocked", out
    assert "TOKEN" not in str(out)


def test_a_disabled_tool_never_reaches_the_handler(home, core, monkeypatch):
    from dataclasses import replace

    tools = core._tools()
    called: list[str] = []
    spec = tools.REGISTRY.get("read_file")
    monkeypatch.setitem(tools.REGISTRY._tools, "read_file",
                        replace(spec, handler=lambda a, c: called.append("ran") or {"ok": True}))
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "file_tools": False})

    out = core.run_server_tool("read_file", {"path": "a.txt"})

    assert "turned off" in out.get("error", "") and called == []
