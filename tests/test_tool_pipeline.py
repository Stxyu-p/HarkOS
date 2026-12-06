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


def test_a_tiered_tool_parks_at_the_pipeline_not_in_its_handler(home, core, monkeypatch):
    """shell used to propose its own approval; the pipeline owns that gate now."""
    tools = core._tools()
    parked: list[dict] = []

    class Queue:
        def propose(self, action, summary, detail="", tier=2, payload=None, *, callback=None, test_proof=None):
            parked.append({"action": action, "tier": tier, "callback": callback, "payload": payload})
            return type("Item", (), {"id": "a1", "click_only": tier >= 4, "summary": summary,
                                     "to_dict": lambda self: {"id": "a1"}})()

    monkeypatch.setattr(tools.REGISTRY.pipeline(), "approval_queue", Queue())

    out = core.run_server_tool("shell", {"command": "rm -rf /tmp/x"})

    assert out["status"] == "needs_approval" and out["tier"] >= 2
    assert parked and parked[0]["action"] == "shell", "the pipeline must park it"
    assert parked[0]["callback"], "an approval that cannot re-run the command is theatre"


def test_an_approved_shell_command_runs(home, core, monkeypatch):
    from dataclasses import replace

    tools = core._tools()
    seen: list[dict] = []
    spec = tools.REGISTRY.get("shell")
    monkeypatch.setitem(tools.REGISTRY._tools, "shell", replace(
        spec, tier=lambda a, c: 3, handler=lambda args, ctx: seen.append(ctx.get("approved")) or {"ok": True}))

    out = core.run_server_tool("shell", {"command": "deploy"},
                               {"approved": True, "approval_source": "ui_click"})

    assert out == {"ok": True} and seen == [True]


def test_a_mission_cannot_call_itself_done_without_one_clean_tool(home, core):
    class Rec:
        steps = [{"tool": "shell", "error": "boom"}]

    ok, note = core._mission_verifier(Rec())

    assert ok is False and "nothing was actually done" in note


def test_a_mission_that_did_work_passes_verification(home, core):
    class Rec:
        steps = [{"tool": "shell", "error": ""}, {"tool": "read_file", "error": "missing"}]

    assert core._mission_verifier(Rec()) == (True, "")


def test_the_call_is_told_to_stay_short_and_to_ask_before_a_risky_click(home, core, monkeypatch):
    monkeypatch.setenv("HARK_STANDALONE", "1")
    text = core.build_system_instruction(core.DEFAULT_SETTINGS, persona="hermes", context={})
    assert "one or two sentences for a simple question" in text
    assert "parks for approval" in text


def test_files_write_parks_with_its_diff_and_the_digest(home, core, monkeypatch):
    root = home.path / "proj"
    root.mkdir()
    target = root / "a.md"
    target.write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root), "file_tools": True})

    tools = core._tools()
    parked: list[dict] = []

    class Queue:
        def propose(self, action, summary, detail="", tier=2, payload=None, *, callback=None, test_proof=None):
            parked.append({"action": action, "summary": summary, "detail": detail, "callback": callback})
            return type("Item", (), {"id": "w1", "click_only": tier >= 4, "summary": summary,
                                     "to_dict": lambda self: {"id": "w1"}})()

    monkeypatch.setattr(tools.REGISTRY.pipeline(), "approval_queue", Queue())

    out = core.run_server_tool("files", {"action": "write", "path": "a.md", "old": "hello", "new": "bye"})

    assert out["status"] == "needs_approval" and out["approval_id"] == "w1"
    assert "hello" in parked[0]["detail"], "the user approves a diff, not a promise"
    assert target.read_text(encoding="utf-8") == "hello\n", "nothing is written before approval"

    parked[0]["callback"](None, True)

    assert target.read_text(encoding="utf-8") == "bye\n", "an approved write must actually land"
