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


def test_pipeline_auto_captures_redacted_and_deduplicated_errors(home, core, monkeypatch):
    from dataclasses import replace

    from hark.agent.evolve import EvolutionEngine

    tools = core._tools()
    spec = tools.REGISTRY.get("read_file")
    monkeypatch.setitem(tools.REGISTRY._tools, "read_file", replace(
        spec, handler=lambda args, ctx: {
            "error": "Request failed: Authorization: Bearer very-secret-token api_key=AIza123456789012345678901234",
            "code": "network_error",
        },
    ))
    evo = EvolutionEngine(base_dir=home.path / ".hark-evolution-test")
    monkeypatch.setattr(core, "get_evolution_engine", lambda: evo)
    monkeypatch.setattr(core, "load_settings", lambda: {
        **core.DEFAULT_SETTINGS, "file_tools": True, "evolution_auto_capture": True,
    })

    first = core.run_server_tool("read_file", {"path": "ordinary.txt", "query": "health"})
    second = core.run_server_tool("read_file", {"path": "ordinary.txt", "query": "health"})

    assert first["code"] == second["code"] == "network_error"
    rows = evo.list_incidents(tool="read_file")
    assert len(rows) == 1 and rows[0]["count"] == 2
    assert "very-secret-token" not in rows[0]["error"]
    assert "AIza123456789012345678901234" not in rows[0]["error"]
    assert rows[0]["context"]["source"] == "tool_pipeline"
    assert rows[0]["context"]["argument_keys"] == ["path", "query"]
    assert "ordinary.txt" not in str(rows[0]["context"])


def test_mission_tool_failures_are_not_captured_twice_by_the_pipeline(home, core, monkeypatch):
    from hark.agent.evolve import EvolutionEngine

    evo = EvolutionEngine(base_dir=home.path / ".hark-evolution-mission")
    monkeypatch.setattr(core, "get_evolution_engine", lambda: evo)
    monkeypatch.setattr(core, "load_settings", lambda: {
        **core.DEFAULT_SETTINGS, "evolution_auto_capture": True,
    })

    result = core.capture_evolution_incident(
        "shell", "command failed", {"__argument_keys": ["command"]},
        {"mission": True, "source": "tool_pipeline"},
    )

    assert result is None
    assert evo.list_incidents() == []


def test_pipeline_auto_capture_respects_the_user_setting(home, core, monkeypatch):
    from dataclasses import replace

    from hark.agent.evolve import EvolutionEngine

    tools = core._tools()
    spec = tools.REGISTRY.get("read_file")
    monkeypatch.setitem(tools.REGISTRY._tools, "read_file", replace(
        spec, handler=lambda args, ctx: {"error": "temporary failure"},
    ))
    evo = EvolutionEngine(base_dir=home.path / ".hark-evolution-disabled")
    monkeypatch.setattr(core, "get_evolution_engine", lambda: evo)
    monkeypatch.setattr(core, "load_settings", lambda: {
        **core.DEFAULT_SETTINGS, "file_tools": True, "evolution_auto_capture": False,
    })

    core.run_server_tool("read_file", {"path": "ordinary.txt"})

    assert evo.list_incidents() == []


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


def test_a_mutating_tool_parks_at_the_pipeline_not_in_its_handler(home, core, monkeypatch):
    """shell used to propose its own approval; the pipeline owns that gate now."""
    tools = core._tools()
    parked: list[dict] = []

    class Queue:
        def propose(self, action, summary, detail="", mutating=True, payload=None, *, callback=None, test_proof=None):
            parked.append({"action": action, "mutating": mutating, "callback": callback, "payload": payload,
                           "summary": summary})
            return type("Item", (), {"id": "a1", "mutating": mutating, "summary": summary,
                                     "to_dict": lambda self: {"id": "a1"}})()

    monkeypatch.setattr(tools.REGISTRY.pipeline(), "approval_queue", Queue())

    out = core.run_server_tool("shell", {"command": "rm -rf /tmp/x"})

    assert out["status"] == "needs_approval" and out["mutating"] is True
    assert parked and parked[0]["action"] == "shell", "the pipeline must park it"
    assert parked[0]["callback"], "an approval that cannot re-run the command is theatre"
    assert "rm -rf /tmp/x" in parked[0]["summary"], "the card must show the command, not the tool name"


def test_an_approved_shell_command_runs(home, core, monkeypatch):
    from dataclasses import replace

    tools = core._tools()
    seen: list[dict] = []
    spec = tools.REGISTRY.get("shell")
    monkeypatch.setitem(tools.REGISTRY._tools, "shell", replace(
        spec, mutating=True, handler=lambda args, ctx: seen.append(ctx.get("approved")) or {"ok": True}))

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
        steps = [{"tool": "read_file", "error": "missing"}, {"tool": "shell", "error": ""}]
        result = "Renamed the file and left a backup."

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
        def propose(self, action, summary, detail="", mutating=True, payload=None, *, callback=None, test_proof=None):
            parked.append({"action": action, "summary": summary, "detail": detail, "callback": callback})
            return type("Item", (), {"id": "w1", "mutating": mutating, "summary": summary,
                                     "to_dict": lambda self: {"id": "w1"}})()

    monkeypatch.setattr(tools.REGISTRY.pipeline(), "approval_queue", Queue())

    out = core.run_server_tool("files", {"action": "write", "path": "a.md", "old": "hello", "new": "bye"})

    assert out["status"] == "needs_approval" and out["approval_id"] == "w1"
    assert "hello" in parked[0]["detail"], "the user approves a diff, not a promise"
    assert target.read_text(encoding="utf-8") == "hello\n", "nothing is written before approval"

    parked[0]["callback"](None, True)

    assert target.read_text(encoding="utf-8") == "bye\n", "an approved write must actually land"


def test_a_mission_parks_its_own_approval_so_nothing_runs_twice(home, core, monkeypatch):
    """MissionRunner re-runs the tool after approval; a pipeline callback would double it."""
    tools = core._tools()
    used: list[str] = []

    class Queue:
        def propose(self, *a, **k):
            used.append("proposed")
            return None

    monkeypatch.setattr(tools.REGISTRY.pipeline(), "approval_queue", Queue())
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True})

    out = core.run_server_tool("shell", {"command": "rm -rf /tmp/x"}, {"mission": True})

    assert out["status"] == "needs_approval" and "approval_id" not in out
    assert used == [], "the runner owns the queue for a mission"


def test_an_act_mutating_follows_the_effect_not_the_name(home, core):
    tools = core._tools()
    mutating = tools._act_mutating

    assert mutating({"action": "click", "name": "Save"}, {}) is False
    assert mutating({"action": "click", "name": "Delete all"}, {}) is True
    assert mutating({"action": "click", "x": 10, "y": 20}, {}) is True, "a blind point click must ask"
    assert mutating({"action": "hotkey", "keys": "ctrl+enter"}, {}) is True, "ctrl+enter submits"
    assert mutating({"action": "hotkey", "keys": "ctrl+c"}, {}) is False
    assert mutating({"action": "drag"}, {}) is True


def test_a_mission_that_ends_on_a_failure_is_not_done(home, core):
    class Rec:
        steps = [{"tool": "shell", "error": ""}, {"tool": "read_file", "error": "missing"}]
        result = "done"

    ok, note = core._mission_verifier(Rec())
    assert ok is False and "last action failed" in note


def test_a_mission_without_an_answer_is_not_done(home, core):
    class Rec:
        steps = [{"tool": "shell", "error": ""}]
        result = "  "

    ok, note = core._mission_verifier(Rec())
    assert ok is False and "without a written result" in note


def test_a_write_is_verified_against_the_file_on_disk(home, core, monkeypatch):
    root = home.path / "proj"
    root.mkdir()
    (root / "a.md").write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root), "file_tools": True})

    out = core.run_server_tool("files", {"action": "write", "path": "a.md",
                                         "old": "hello", "new": "bye"},
                               {"approved": True, "approval_source": "ui_click"})

    assert out["status"] == "applied" and out["verification"]["ok"] is True
    assert out["verification"]["digest_matches"] is True


def test_a_write_whose_result_does_not_match_is_not_verified(home, core, monkeypatch):
    root = home.path / "proj"
    root.mkdir()
    (root / "a.md").write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root), "file_tools": True})

    tools = core._tools()
    real = tools._verify_written
    monkeypatch.setattr(tools, "_verify_written", real)  # the spec holds the real hook
    out = core.run_server_tool("files", {"action": "write", "path": "a.md",
                                         "old": "hello", "new": "bye"},
                               {"approved": True, "approval_source": "ui_click"})
    # a writer that lies about its digest must fail verification
    forged = {**out, "digest": "0" * 64}
    assert real({}, forged, {})["ok"] is False


def test_a_mission_with_a_failed_postcondition_is_not_done(home, core):
    class Rec:
        steps = [{"tool": "files", "error": "",
                  "output": {"status": "applied", "verification": {"ok": False, "error": "digest mismatch"}}}]
        result = "wrote the file"

    ok, note = core._mission_verifier(Rec())
    assert ok is False and "could not be verified" in note



def test_a_failed_verify_hook_marks_the_tool_call_failed(home, core, monkeypatch):
    from dataclasses import replace

    tools = core._tools()
    spec = tools.REGISTRY.get("read_file")
    monkeypatch.setitem(tools.REGISTRY._tools, "read_file", replace(
        spec,
        handler=lambda args, ctx: {"ok": True, "result": "pretend success"},
        verify=lambda args, result, ctx: {"ok": False, "error": "state did not change"},
    ))

    out = core.run_server_tool("read_file", {"path": "a.txt"})

    assert out["code"] == "verification_failed"
    assert out["error"] == "state did not change"
    assert out["verification"]["ok"] is False


def test_a_verifier_exception_is_not_reported_as_tool_success(home, core, monkeypatch):
    from dataclasses import replace

    tools = core._tools()
    spec = tools.REGISTRY.get("read_file")

    def broken_verifier(args, result, ctx):
        raise RuntimeError("verification backend unavailable")

    monkeypatch.setitem(tools.REGISTRY._tools, "read_file", replace(
        spec,
        handler=lambda args, ctx: {"ok": True, "result": "pretend success"},
        verify=broken_verifier,
    ))

    out = core.run_server_tool("read_file", {"path": "a.txt"})

    assert out["code"] == "verification_failed"
    assert "verification backend unavailable" in out["error"]
    assert out["verification"]["ok"] is False


def test_shell_has_its_own_gate(home, core, monkeypatch):
    """shell was gated by desktop_tools, so turning desktop control off killed the shell too."""
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": False})
    names = [t["declaration"]["name"] for t in core.tool_catalog(core.load_settings())]
    assert "shell" in names and "act" not in names

    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "shell_tools": False})
    names = [t["declaration"]["name"] for t in core.tool_catalog(core.load_settings())]
    assert "shell" not in names and "files" in names


def test_read_file_alias_uses_the_same_scope_as_files_read(home, core, monkeypatch):
    """read_file rejected absolute paths and dotfiles while files(action='read') accepted them."""
    monkeypatch.setattr(core, "load_settings", lambda: {
        **core.DEFAULT_SETTINGS, "project_root": str(home.path), "fs_access_mode": "user_home"})
    target = home.path / "note.txt"
    target.write_text("hello alias\n", encoding="utf-8")
    out = core.run_server_tool("read_file", {"path": str(target)})
    assert "error" not in out, out
    assert "hello alias" in str(out.get("text") or "")
