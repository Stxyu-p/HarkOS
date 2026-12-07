"""Behaviour contracts for the hark backend core (no network: Google calls are stubbed)."""

from __future__ import annotations

import subprocess

import pytest

import json
from pathlib import Path


def _stub_google(core, monkeypatch):
    calls = []

    def fake(url, key, body=None):
        calls.append({"url": url, "key": key, "body": body})
        if url.startswith(core.TOKEN_URL):
            return {"name": "auth_tokens/test-token"}
        return {"models": [
            {"name": "models/gemini-3.8-live", "displayName": "Gemini 3.8 Live",
             "supportedGenerationMethods": ["bidiGenerateContent"]},
            {"name": "models/gemini-3.5-transcribe-live", "displayName": "Transcribe",
             "supportedGenerationMethods": ["bidiGenerateContent"]},
            {"name": "models/gemini-3.6-flash", "supportedGenerationMethods": ["generateContent"]},
        ]}

    monkeypatch.setattr(core, "_google_request", fake)
    return calls


def test_session_locks_setup_and_never_returns_the_key(home, core, monkeypatch):
    home.write(env="GEMINI_LIVE_API_KEY=sk-test-123\n")
    calls = _stub_google(core, monkeypatch)
    out = core.create_session({"voice": "Kore", "persona": "concise"})

    assert out["token"] == "auth_tokens/test-token"
    assert "sk-test-123" not in json.dumps(out)
    mint = calls[-1]
    assert mint["key"] == "sk-test-123" and mint["body"]["uses"] == 1
    setup = mint["body"]["bidiGenerateContentSetup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"
    names = {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
    assert {"ask_hermes", "list_threads", "message_thread", "recall_memory", "end_call"} <= names
    assert {r["name"] for r in out["tools"]} == names  # every declared tool has a client route


def test_profile_key_resolution_is_scoped(home, core, tmp_path):
    from agent.secret_scope import build_profile_secret_scope, reset_secret_scope, set_secret_scope

    home.write(env="GEMINI_API_KEY=key-from-a\n")
    other = tmp_path / "other"
    other.mkdir()
    (other / ".env").write_text("GOOGLE_API_KEY=key-from-b\n", encoding="utf-8")
    assert core.resolve_api_key() == ("key-from-a", "GEMINI_API_KEY")
    token = set_secret_scope(build_profile_secret_scope(other), profile_home=str(other))
    try:
        assert core.resolve_api_key() == ("key-from-b", "GOOGLE_API_KEY")
    finally:
        reset_secret_scope(token)


def test_no_key_is_a_clear_412(home, core):
    try:
        core.create_session({})
    except core.GeminiApiError as exc:
        assert exc.status == 412 and "key" in str(exc).lower()
    else:
        raise AssertionError("expected GeminiApiError")


def test_overrides_are_validated(home, core, monkeypatch):
    home.write(env="GEMINI_LIVE_API_KEY=k\n")
    calls = _stub_google(core, monkeypatch)
    try:
        core.create_session({"model": "../../etc/passwd"})
    except core.GeminiApiError as exc:
        assert exc.status == 400
    else:
        raise AssertionError("bad model accepted")
    out = core.create_session({"persona": "not-a-persona", "voice": "x; rm -rf", "model": "gemini-2.5-flash-native-audio-latest"})
    assert out["persona"] == "hermes" and out["voice"] == core.DEFAULT_VOICE
    assert calls[-1]["body"]["bidiGenerateContentSetup"]["model"] == "models/gemini-2.5-flash-native-audio-latest"


def test_settings_drive_tools_and_personas(home, core, monkeypatch):
    home.write(
        config=(f"plugins:\n  entries:\n    {core.PLUGIN_ID}:\n      settings:\n        system_checks: true\n"
                "        thread_control: false\n        google_search: false\n        model: gemini-3.8-live-extended-thinking\n"
                "        custom_personas: {Pirate Captain: 'Talk like a friendly pirate.'}\n"),
        env="GEMINI_LIVE_API_KEY=k\n")
    calls = _stub_google(core, monkeypatch)
    out = core.create_session({"persona": "pirate-captain"})
    setup = calls[-1]["body"]["bidiGenerateContentSetup"]
    names = {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
    assert "system_check" in names and "list_threads" not in names
    assert not any("googleSearch" in t for t in setup["tools"])
    assert setup["model"] == "models/gemini-3.8-live-extended-thinking"
    assert out["persona"] == "pirate-captain"
    assert "friendly pirate" in setup["systemInstruction"]["parts"][0]["text"]


def test_resume_handle_and_context_ride_in_the_locked_setup(home, core, monkeypatch):
    home.write(env="GEMINI_LIVE_API_KEY=k\n")
    calls = _stub_google(core, monkeypatch)
    core.create_session({"resume_handle": "CiQabc123-handle", "context": {
        "chat_title": "Fix the build", "recent": [{"role": "user", "text": "the CI is red"}]}})
    setup = calls[-1]["body"]["bidiGenerateContentSetup"]
    assert setup["sessionResumption"] == {"handle": "CiQabc123-handle"}
    text = setup["systemInstruction"]["parts"][0]["text"]
    assert "Fix the build" in text and "the CI is red" in text


def test_model_list_keeps_conversational_live_models(home, core, monkeypatch):
    _stub_google(core, monkeypatch)
    ids = [m["id"] for m in core.list_live_models("k2")]
    assert ids == ["gemini-3.8-live"]
    assert "gemini-3.5-transcribe-live" in [m["id"] for m in core.list_live_models("k2", include_all=True)]


def test_builtin_memory_recall(home, core):
    (home.path / "memories" / "USER.md").write_text(
        "User prefers metric units.\n§\nProject codename is BLUEBIRD.\n", encoding="utf-8")
    out = core.recall_memory("what is the codename of the project")
    assert any("BLUEBIRD" in e for e in out["builtin"])
    assert not any("metric" in e for e in out["builtin"])


def test_system_checks_are_opt_in_and_fixed(home, core):
    assert "error" in core.system_check("time")
    home.write(config=f"plugins:\n  entries:\n    {core.PLUGIN_ID}:\n      settings:\n        system_checks: true\n")
    assert core.system_check("time")["output"]
    assert "error" in core.system_check("rm -rf /")


def test_condense_messages_is_speakable():
    import hark_core as core
    rows = core.condense_messages([
        {"role": "user", "content": "deploy it"},
        {"role": "assistant", "content": None, "tool_calls": [{"function": {"name": "terminal"}}]},
        {"role": "tool", "name": "terminal", "content": "ok"},
        {"role": "assistant", "content": [{"type": "text", "text": "Deployed   to prod."}]},
    ], limit=8)
    assert rows[-1] == {"role": "assistant", "text": "Deployed to prod."}
    assert rows[1]["text"] == "[calling terminal]"


def test_mcp_catalog_reaches_the_instructions_and_can_be_turned_off(home, core, monkeypatch):
    home.write(env="GEMINI_LIVE_API_KEY=k\n")
    calls = _stub_google(core, monkeypatch)
    core.create_session({"context": {"mcp": [{"server": "ledger", "tools": ["mcp_ledger_search", "bad name;rm"]}]}})
    setup = calls[-1]["body"]["bidiGenerateContentSetup"]
    text = setup["systemInstruction"]["parts"][0]["text"]
    assert "- ledger: mcp_ledger_search, badnamerm" in text
    names = {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
    assert {"list_mcp_tools", "use_mcp_tool"} <= names

    home.write(config=f"plugins:\n  entries:\n    {core.PLUGIN_ID}:\n      settings:\n        mcp_tools: false\n",
               env="GEMINI_LIVE_API_KEY=k\n")
    core.create_session({"context": {"mcp": [{"server": "ledger", "tools": ["mcp_ledger_search"]}]}})
    setup = calls[-1]["body"]["bidiGenerateContentSetup"]
    assert "MCP tools connected" not in setup["systemInstruction"]["parts"][0]["text"]
    assert "use_mcp_tool" not in {d["name"] for d in setup["tools"][0]["functionDeclarations"]}


def test_external_memory_goes_through_hermes_not_a_private_import(home, core, monkeypatch):
    monkeypatch.setattr(core, "_active_memory_provider_name", lambda: "honcho")
    out = core.recall_memory("how I like apps to look")
    assert out["provider"] == "honcho" and "ask_hermes" in out["note"]
    source = Path(core.__file__).read_text(encoding="utf-8")
    assert "plugins.memory" not in source


def test_session_can_drop_search_after_a_quota_close(home, core, monkeypatch):
    home.write(env="GEMINI_LIVE_API_KEY=k\n")
    calls = _stub_google(core, monkeypatch)
    core.create_session({"no_search": True})
    setup = next(c for c in calls if c["url"].startswith(core.TOKEN_URL))["body"]["bidiGenerateContentSetup"]
    assert not any("googleSearch" in t for t in setup["tools"])



def test_voice_uses_three_tier_hands_free_autonomy(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="hermes", context={})
    assert "3-tier autonomy" in text
    assert "Tier 0 (auto-run immediately, no confirmation)" in text
    assert "Tier 2 (confirm first)" in text


def test_voice_tries_before_it_says_no(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="hermes", context={})
    assert "unless Hermes has tried" in text
    assert "still do the job" in text
    assert "never drop the task" in text
    assert "only if the update says so" in text


def test_voice_structures_requests_and_clarifies_material_ambiguity(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="hermes", context={})
    assert "goal, actions, context and constraints, and success condition" in text
    assert "ask one concise question before delegating" in text
    assert "If the ambiguity would change what you do" in text
    assert "Do not ask about details that do not change the work" in text


def test_voice_preserves_user_words_and_does_not_invent_scope(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="hermes", context={})
    assert "Preserve the user's intent and constraints" in text
    assert "do not add steps, targets or permissions they did not give" in text
    assert "Put unresolved assumptions in the request" in text


class _FakePhone:
    def __init__(self, grants=("alarms.manage", "reminders.read", "reminders.write"), result=None):
        self.grants, self.result, self.calls = list(grants), result or {"status": "succeeded"}, []

    def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "mobile_devices":
            return json.dumps({"profile": "default", "devices": [{"id": "d1", "grants": self.grants}]})
        return json.dumps({"id": "r1", "device_id": "d1", "profile": "default", "current_access": {}, **self.result})


def _tool_names(core, settings):
    return {t["declaration"]["name"] for t in core.tool_catalog(settings)}


def test_phone_tools_follow_the_grants_on_the_phone(home, core, monkeypatch):
    settings = core.load_settings()
    monkeypatch.setattr(core, "_phone_registry", lambda: None)
    assert not any(n.startswith("mobile_") for n in _tool_names(core, settings))

    monkeypatch.setattr(core, "_phone_registry", lambda: _FakePhone(grants=["alarms.manage"]))
    names = _tool_names(core, settings)
    assert {"mobile_alarm_create", "mobile_timer_start", "mobile_request_result"} <= names
    assert "mobile_reminder_create" not in names

    monkeypatch.setattr(core, "_phone_registry", lambda: _FakePhone(grants=["health.read", "location.read"]))
    assert not any(n.startswith("mobile_") for n in _tool_names(core, settings))

    monkeypatch.setattr(core, "_phone_registry", lambda: _FakePhone())
    assert "mobile_reminder_create" in _tool_names(core, settings)
    assert not any(n.startswith("mobile_") for n in _tool_names(core, {**settings, "phone_tools": False}))
    setup, routes = core.build_setup(settings, model="m", voice="Kore", persona="hermes", context={"time_zone": "Europe/London"})
    text = setup["systemInstruction"]["parts"][0]["text"]
    assert "iPhone is paired" in text and "Europe/London" in text
    assert {"name": "mobile_alarm_create", "where": "server"} in routes


def test_phone_tools_come_from_the_registry_only(core, monkeypatch):
    import sys
    import types

    class Registry:
        def __init__(self, entries):
            self.entries = entries

        def get_entry(self, name):
            return self.entries.get(name)

    loaded = []
    plugins = types.ModuleType("hermes_cli.plugins")
    plugins.discover_plugins = lambda: loaded.append(True)
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins", plugins)
    tools_pkg = types.ModuleType("tools")
    registry_mod = types.ModuleType("tools.registry")
    monkeypatch.setitem(sys.modules, "tools", tools_pkg)
    monkeypatch.setitem(sys.modules, "tools.registry", registry_mod)

    registry_mod.registry = Registry({})
    assert core._phone_registry() is None
    assert core.run_phone_tool("mobile_alarm_create", {"time": "07:00"}) == {"error": core._PHONE_NOT_LOADED}
    assert "not loaded" in core._PHONE_NOT_LOADED
    registry_mod.registry = Registry({"mobile_alarm_create": object()})
    assert core._phone_registry() is registry_mod.registry
    assert loaded == []  # never loads other plugins itself


def test_phone_tool_calls_are_limited_and_honest(home, core, monkeypatch):
    phone = _FakePhone()
    monkeypatch.setattr(core, "_phone_registry", lambda: phone)
    out = core.run_server_tool("mobile_alarm_create", {"time": "07:15", "device_id": "other", "surprise": 1})
    name, sent = phone.calls[-1]
    assert name == "mobile_alarm_create" and sent["time"] == "07:15"
    assert "device_id" not in sent and "surprise" not in sent and sent["idempotency_key"]
    assert out["status"] == "succeeded" and out["request_id"] == "r1"
    assert "current_access" not in out and "device_id" not in out

    core.run_server_tool("mobile_alarm_create", {"time": "07:15"})
    assert phone.calls[-1][1]["idempotency_key"] == sent["idempotency_key"]

    phone.result = {"status": "pending"}
    assert "not done yet" in core.run_server_tool("mobile_timer_start", {"duration_seconds": 60})["note"]
    phone.result = {"status": "failed", "error": "no grant"}
    assert "did not happen" in core.run_server_tool("mobile_timer_start", {"duration_seconds": 61})["note"]

    assert "error" in core.run_server_tool("mobile_health_summary", {})
    assert "error" in core.run_server_tool("mobile_location", {})
    before = len(phone.calls)
    monkeypatch.setattr(core, "load_settings", lambda: {"phone_tools": False})
    assert "error" in core.run_server_tool("mobile_alarm_cancel", {"id": "a"})
    assert len(phone.calls) == before


def test_agent_is_named_after_the_profile(home, core):
    assert core.agent_name() == "Hermes"
    (core._home() / "profile.yaml").write_text("description: marketing\ndisplay_name: 'Reach'\n", encoding="utf-8")
    assert core.agent_name() == "Reach"
    (core._home() / "profile.yaml").write_text("ui_meta:\n  hermes-bots:\n    title: Soren\n", encoding="utf-8")
    assert core.agent_name() == "Soren"
    (core._home() / "profile.yaml").write_text("display_name: Reach\n", encoding="utf-8")
    settings = core.load_settings()
    text = core.build_system_instruction(settings, persona="hermes", context={})
    assert "You are Reach" in text and "Your name is Reach" in text and "speak of that work as your own" in text and "[Hermes update]" in text
    assert "HER-meez" not in text
    setup, _ = core.build_setup(settings, model="m", voice="Kore", persona="hermes", context={})
    ask = next(d for d in setup["tools"][0]["functionDeclarations"] if d["name"] == "ask_hermes")
    assert "Hand a request to Reach" in ask["description"]

def test_session_reports_the_project_root(home, core, monkeypatch):
    monkeypatch.setattr(core, "_google_request", lambda *a, **k: {"name": "tok"})
    monkeypatch.setattr(core, "resolve_api_key", lambda: ("k", "env"))
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": "C:/Users/dev/Workspace/sample-project"})
    out = core.create_session({})
    assert out["project_root"] == "C:/Users/dev/Workspace/sample-project"


def test_session_without_a_project_root_says_so(home, core, monkeypatch):
    monkeypatch.setattr(core, "_google_request", lambda *a, **k: {"name": "tok"})
    monkeypatch.setattr(core, "resolve_api_key", lambda: ("k", "env"))
    out = core.create_session({})
    assert out["project_root"] == ""


def test_project_root_is_the_one_workspace_folder(home, core, tmp_path):
    project, terminal = tmp_path / "project", tmp_path / "terminal"
    project.mkdir()
    terminal.mkdir()
    home.write(config=f"terminal:\n  cwd: {terminal.as_posix()}\n")
    assert core._workspace_cwd() == terminal.as_posix()
    home.write(config=(f"terminal:\n  cwd: {terminal.as_posix()}\n"
                       f"plugins:\n  entries:\n    {core.PLUGIN_ID}:\n      settings:\n"
                       f"        project_root: {project.as_posix()}\n"))
    assert core._workspace_cwd() == project.as_posix()


def test_run_readonly_is_offered_only_where_the_sandbox_can_run(home, core, monkeypatch):
    settings = {**core.DEFAULT_SETTINGS, "readonly_shell": True}

    def names():
        return {t["declaration"]["name"] for t in core.tool_catalog(settings)}

    monkeypatch.setattr(core.os, "name", "nt")
    assert "run_readonly" not in names()
    monkeypatch.setattr(core.os, "name", "posix")
    assert "run_readonly" in names()


def test_ask_hermes_picks_a_place_instead_of_asking(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="hermes", context={})
    assert "ask the user where" not in text
    setup, _ = core.build_setup(core.load_settings(), model="m", voice="Kore", persona="hermes", context={})
    ask = next(d for d in setup["tools"][0]["functionDeclarations"] if d["name"] == "ask_hermes")
    assert ask["parameters"]["required"] == ["request"]


def test_recall_memory_reads_memcore_directly(home, core, monkeypatch):
    """One hop, not a Hermes turn: the voice asks memcore and gets its memories back."""
    monkeypatch.setattr(core, "_active_memory_provider_name", lambda: "memcore")
    monkeypatch.setattr(core, "_memcore_cli", lambda *a: subprocess.CompletedProcess(
        a, 0, stdout="[mem-abc123abc123] (SHARED, accepted) hark saves memory through memcore" + chr(10) + "    rank=-1.2" + chr(10), stderr=""))
    out = core.recall_memory("hark")
    assert out["memcore"] == ["[mem-abc123abc123] (SHARED, accepted) hark saves memory through memcore"]
    assert "note" not in out


def test_remember_saves_through_memcore(home, core, monkeypatch):
    monkeypatch.setattr(core, "_active_memory_provider_name", lambda: "memcore")
    seen = {}

    def fake(*args):
        seen["args"] = args
        return subprocess.CompletedProcess(args, 0, stdout="saved mem-0123456789ab" + chr(10), stderr="")

    monkeypatch.setattr(core, "_memcore_cli", fake)
    out = core.remember("ผู้ใช้ชอบฟอนต์ Sarabun", "preference")
    assert out["status"] == "saved" and out["id"] == "mem-0123456789ab"
    assert seen["args"][0] == "remember" and "--type" in seen["args"] and "--project" in seen["args"]


def test_remember_refuses_a_provider_it_cannot_write(home, core, monkeypatch):
    monkeypatch.setattr(core, "_active_memory_provider_name", lambda: "honcho")
    assert "error" in core.remember("anything")


def test_remember_is_in_the_catalog(home, core):
    assert "remember" in {t["declaration"]["name"] for t in core.tool_catalog(core.load_settings())}


def test_the_voice_must_delegate_a_question_that_needs_thinking(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="hermes", context={})
    assert "never a one-sentence answer" in text
    assert "structured list" in text
    assert "instead of ending the turn" in text


def test_the_live_persona_allows_a_real_list(home, core):
    style = core.personas()["mika"]["style"]
    assert "one item per sentence" in style


def test_the_default_turn_sends_a_patient_end_of_speech_window(home, core, monkeypatch):
    """An absent realtimeInputConfig lets Gemini cut the turn at short pauses (Thai especially)."""
    home.write(env="GEMINI_LIVE_API_KEY=sk-test-123\n")
    calls = _stub_google(core, monkeypatch)

    core.create_session({})
    aad = calls[-1]["body"]["bidiGenerateContentSetup"]["realtimeInputConfig"]["automaticActivityDetection"]
    assert aad == {"endOfSpeechSensitivity": "END_SENSITIVITY_LOW", "silenceDurationMs": 900}

    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "turn_detection": "snappy"})
    core.create_session({})
    aad = calls[-1]["body"]["bidiGenerateContentSetup"]["realtimeInputConfig"]["automaticActivityDetection"]
    assert aad["silenceDurationMs"] == 350


def test_a_noisy_room_widens_end_of_speech(home, core, monkeypatch):
    """Adaptive endpointing: the engine's measured ambient level widens the window further."""
    home.write(env="GEMINI_LIVE_API_KEY=sk-test-123\n")
    calls = _stub_google(core, monkeypatch)

    def window():
        return calls[-1]["body"]["bidiGenerateContentSetup"]["realtimeInputConfig"]["automaticActivityDetection"]

    core.create_session({"noise": 0.005})
    assert window()["silenceDurationMs"] == 900

    core.create_session({"noise": 0.05})
    assert window()["endOfSpeechSensitivity"] == "END_SENSITIVITY_LOW"
    assert window()["silenceDurationMs"] == 1400

    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "adaptive_endpointing": False})
    core.create_session({"noise": 0.05})
    assert window()["silenceDurationMs"] == 900


def test_tool_earcon_is_a_setting_the_session_reports(home, core, monkeypatch):
    home.write(env="GEMINI_LIVE_API_KEY=sk-test-123\n")
    _stub_google(core, monkeypatch)

    assert core.create_session({})["tool_earcon"] is True
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "tool_earcon": False})
    assert core.create_session({})["tool_earcon"] is False


def test_tool_queue_is_a_setting_the_session_reports(home, core, monkeypatch):
    home.write(env="GEMINI_LIVE_API_KEY=sk-test-123\n")
    _stub_google(core, monkeypatch)

    session = core.create_session({})
    assert session["tool_queue"] is True
    assert session["tool_queue_depth"] == 8
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "tool_queue": False, "tool_queue_depth": 3})
    session = core.create_session({})
    assert session["tool_queue"] is False
    assert session["tool_queue_depth"] == 3
    assert "run one at a time" in core._POLICY


def _events(home, rows):
    path = home.path / "hark"
    path.mkdir(parents=True, exist_ok=True)
    (path / "events.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def test_the_journal_splits_running_from_finished_and_drops_the_old(home, core):
    import datetime as _d
    now = _d.datetime.now().astimezone()
    recent = (now - _d.timedelta(minutes=2)).isoformat(timespec="seconds")
    old = (now - _d.timedelta(minutes=90)).isoformat(timespec="seconds")
    _events(home, [
        {"ts": recent, "event": "job.start", "job": "d1", "session": "s1",
         "args": json.dumps({"request": "build it"})},
        {"ts": recent, "event": "job.end", "job": "d1", "status": "complete"},
        {"ts": recent, "event": "job.start", "job": "d2", "session": "s2",
         "args": json.dumps({"request": "still going"})},
        {"ts": old, "event": "job.start", "job": "d3", "session": "s3",
         "args": json.dumps({"request": "yesterday"})},
    ])
    out = core.journal_state()
    assert [job["job"] for job in out["finished"]] == ["d1"]
    assert [job["job"] for job in out["running"]] == ["d2"]


def test_the_tool_descriptions_name_the_id_they_take(home, core):
    tools = {t["declaration"]["name"]: t["declaration"] for t in core.tool_catalog(core.load_settings())}
    assert "job id from check_hermes" in tools["read_thread"]["parameters"]["properties"]["thread_id"]["description"]


def test_the_event_log_is_trimmed_when_it_grows(home, core):
    path = home.path / "hark" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"event": "turn.end", "n": i}) + "\n" for i in range(200)), encoding="utf-8")
    assert core.trim_event_log(path, max_bytes=100, keep=10) is True
    kept = path.read_text(encoding="utf-8").splitlines()
    assert len(kept) == 10
    assert json.loads(kept[-1])["n"] == 199


def test_the_journal_note_goes_to_its_own_project(home, core, monkeypatch):
    seen = []

    def fake(*args):
        seen.append(args)
        return type("Done", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(core, "_memcore_cli", fake)
    out = core.journal_note({"asked": ["check the build"], "running": ["build it"]})
    assert out["status"] == "saved"
    saved = next(args for args in seen if args[0] == "remember")
    assert saved[saved.index("--project") + 1] == "hark"


def test_a_missing_journal_project_is_created_before_the_note(home, core, monkeypatch):
    memory = core._memory()
    monkeypatch.setattr(memory, "_READY_PROJECTS", set())
    seen = []

    def fake(*args):
        seen.append(args)
        return type("Done", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(core, "_memcore_cli", fake)
    core.journal_note({"asked": ["note it"]})
    assert seen[0][:3] == ("project", "add", "hark")
    assert seen[1][:2] == ("agent", "add")
    assert seen[2][:3] == ("member", "add", "hark")
    assert seen[3][0] == "remember"


def test_an_error_line_on_stdout_is_not_a_saved_note(home, core, monkeypatch):
    memory = core._memory()
    monkeypatch.setattr(memory, "ensure_project", lambda *a, **kw: True)
    monkeypatch.setattr(core, "_memcore_cli", lambda *a: type(
        "Done", (), {"returncode": 0, "stdout": "error: missing_project:hark\n", "stderr": ""})())
    out = core.journal_note({"asked": ["note it"]})
    assert out["status"] == "refused" and "missing_project" in out["detail"]


def test_the_instructions_carry_the_previous_call(home, core, monkeypatch):
    monkeypatch.setattr(core, "journal_state", lambda: {
        "window_minutes": 10, "finished": [],
        "running": [{"job": "d2", "session": "s2", "request": "still going", "minutes_ago": 3}]})
    text = core.build_system_instruction(core.DEFAULT_SETTINGS, persona="hermes", context={})
    assert "still going" in text
    assert "Never ask for it again" in text


def test_a_standalone_call_is_never_told_about_tools_it_cannot_call(home, core, monkeypatch):
    monkeypatch.setenv("HARK_STANDALONE", "1")
    names = {t["declaration"]["name"] for t in core.tool_catalog(core.DEFAULT_SETTINGS)}
    assert "ask_hermes" not in names, "standalone has no delegation tool"

    text = core.build_system_instruction(core.DEFAULT_SETTINGS, persona="hermes", context={})
    for tool in ("ask_hermes", "check_hermes", "list_threads", "read_thread", "message_thread", "stop_thread"):
        assert tool not in text, f"the call is told to use {tool}, which it does not have"


def test_the_catalog_offers_one_door_per_desktop_action(home, core, monkeypatch):
    monkeypatch.setenv("HARK_STANDALONE", "1")
    names = {t["declaration"]["name"] for t in core.tool_catalog(core.DEFAULT_SETTINGS)}
    assert "act" in names
    for gone in ("desktop_click", "desktop_scroll"):
        assert gone not in names, f"{gone} duplicates an act action and only widens the schema"


def test_a_wrong_path_says_where_the_file_really_is(home, core, monkeypatch):
    root = _project(home, {"hark/README.md": "hello\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    got = core.read_project_file({"path": "README.md"})
    assert "No file at README.md" in got["error"]
    assert "hark/README.md" in got["error"], "the near miss is named so the next call can fix itself"
    assert "Pass one of those" in got["error"]


def _project(home, files):
    root = home.path / "proj"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_read_file_is_scoped_and_numbered(home, core, monkeypatch):
    root = _project(home, {"src/a.py": "one\ntwo\nthree\n", ".env": "TOKEN=x\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    got = core.read_project_file({"path": "src/a.py", "offset": 2, "limit": 1})
    assert got["from"] == 2 and got["to"] == 2 and got["lines"] == 3
    assert "2  two" in got["text"]

    assert "outside the project" in core.read_project_file({"path": "../outside.txt"})["error"]
    assert "relative to the project" in core.read_project_file({"path": "/etc/passwd"})["error"]
    assert "Hidden" in core.read_project_file({"path": ".env"})["error"]


def test_read_file_refuses_without_a_project_folder(home, core, monkeypatch):
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "project_root": ""})
    assert "No project folder" in core.read_project_file({"path": "a.py"})["error"]


def test_grep_finds_where_it_lives_and_skips_hidden(home, core, monkeypatch):
    root = _project(home, {"src/a.py": "def alpha():\n    pass\n", "src/b.py": "alpha = 1\n",
                           ".git/config": "alpha\n", "notes.md": "Alpha here\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    out = core.grep_project({"pattern": "alpha"})
    assert {(hit["file"], hit["line"]) for hit in out["hits"]} == {("src/a.py", 1), ("src/b.py", 1)}
    assert core.grep_project({"pattern": "alpha", "ignore_case": True, "glob": "*.md"})["hits"][0]["file"] == "notes.md"
    assert core.grep_project({"pattern": "alpha", "limit": 1})["truncated"] is True


def test_the_file_tools_can_be_turned_off(home, core, monkeypatch):
    on = {t["declaration"]["name"] for t in core.tool_catalog({**core.DEFAULT_SETTINGS, "file_tools": True})}
    off = {t["declaration"]["name"] for t in core.tool_catalog({**core.DEFAULT_SETTINGS, "file_tools": False})}
    assert {"read_file", "grep_project"} <= on
    assert not {"read_file", "grep_project"} & off


def test_an_edit_waits_for_the_user_and_keeps_a_backup(home, core, monkeypatch):
    root = _project(home, {"a.md": "hello\nworld\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    out = core.edit_project_file({"path": "a.md", "old": "world", "new": "moon"})
    assert out["status"] == "needs_approval" and out["line"] == 2
    assert (root / "a.md").read_text(encoding="utf-8") == "hello\nworld\n", "nothing is written yet"

    done = core.answer_edit(True, out["id"])
    assert done["status"] == "applied"
    assert (root / "a.md").read_text(encoding="utf-8") == "hello\nmoon\n"
    assert list(root.glob("a.md.bak-*")), "the old content is kept"


def test_an_edit_refuses_what_it_cannot_pin_down(home, core, monkeypatch):
    root = _project(home, {"a.md": "dup\ndup\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    assert "appears 2 times" in core.edit_project_file({"path": "a.md", "old": "dup", "new": "x"})["error"]
    assert "not in the file" in core.edit_project_file({"path": "a.md", "old": "nope", "new": "x"})["error"]
    assert "outside the project" in core.edit_project_file({"path": "../a.md", "new": "x"})["error"]


def test_look_is_on_by_default_and_can_be_turned_off(home, core, monkeypatch):
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "screen_look": False})
    assert "is off" in core.capture_screen()["error"]
    off_names = {t["declaration"]["name"] for t in core.tool_catalog({**core.DEFAULT_SETTINGS, "screen_look": False})}
    assert "look" not in off_names
    on_names = {t["declaration"]["name"] for t in core.tool_catalog(core.DEFAULT_SETTINGS)}
    assert "look" in on_names


def test_look_returns_an_image_when_it_can(home, core, monkeypatch):
    import base64 as _b64
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "screen_look": True})
    jpg = b"JPGprobe-bytes"
    monkeypatch.setattr(core, "_capture_windows", lambda out, width: out.write_bytes(jpg))
    got = core.capture_screen()
    assert got["mime"] == "image/jpeg" and got["bytes"] == len(jpg)
    assert got["image"] == _b64.b64encode(jpg).decode()


def test_every_writable_setting_has_a_field_on_the_screen(home, core):
    """The settings screen is data: a new key in WRITABLE without a field here is a silent gap."""
    import re as _re
    from pathlib import Path as _Path
    engine_dir = _Path(core.__file__).parent / "src" / "engine"
    engine = "".join(p.read_text(encoding="utf-8") for p in sorted(engine_dir.glob("*.js")))
    block = engine[engine.index("function harkSettingsSections"):engine.index("function harkClip")]
    shown = set(_re.findall(r"key: '([a-z_]+)'", block))
    # These are chosen on the stage, persona editor, or v3 Standalone Settings Studio.
    elsewhere = {
        "model", "voice", "persona", "custom_instructions", "custom_personas",
        "brain_mode", "brain_base_url", "brain_model", "brain_api_key", "brain_api_key_env",
        "fs_access_mode", "orb_skin", "auto_vision", "vision_crop",
        "trinity_memcore", "trinity_skill_proof", "trinity_trimtok",
        "persona_warmth", "persona_pushback", "persona_verbosity", "persona_playfulness",
        "user_name", "agent_name", "primary_language",
        "hotkeys_enabled", "hotkey_call", "hotkey_mute", "hotkey_dictate",
        "hotkey_translate", "hotkey_orb", "hotkey_point_ask",
        "dictate_default_mode", "app_mode", "dictate_restore_clipboard", "tts_voice",
        "mission_max_steps", "evolution_auto_capture",
        "orb_floating", "orb_gestures",
    }
    missing = set(core.WRITABLE) - shown - elsewhere
    assert not missing, f"settings with no field on the screen: {sorted(missing)}"
    assert not shown - set(core.WRITABLE), f"fields for keys the backend would refuse: {sorted(shown - set(core.WRITABLE))}"


def test_settings_validation_has_no_python_traps(home, core, monkeypatch):
    """bool is an int, and a persona may arrive with the persona it names."""
    store = {"cfg": {}}

    def fake_read():
        return json.loads(json.dumps(store["cfg"]))

    def fake_save(cfg, **kwargs):
        store["cfg"] = cfg

    monkeypatch.setitem(__import__("sys").modules, "hermes_cli.config", type("M", (), {
        "load_config_readonly": staticmethod(fake_read),
        "save_config": staticmethod(fake_save)
    }))
    with pytest.raises(ValueError, match="must be an int"):
        core.save_settings({"tool_queue_depth": True})
    core.save_settings({"custom_personas": {"pirate": "Talk like a pirate."}, "persona": "pirate"})
    written = store["cfg"]["plugins"]["entries"]["hark"]["settings"]
    assert written["persona"] == "pirate"


def test_defaults_are_never_handed_out_by_reference(home, core):
    first = core.load_settings()
    first["custom_personas"]["leak"] = "should not stick"
    assert "leak" not in core.load_settings()["custom_personas"]
    assert "leak" not in core.DEFAULT_SETTINGS["custom_personas"]


def test_the_manifest_version_is_read_from_the_yaml(home, core):
    text = (Path(core.__file__).parent / "plugin.yaml").read_text(encoding="utf-8")
    assert f"version: {core.VERSION}" in text


def test_undo_puts_the_file_back(home, core, monkeypatch):
    root = _project(home, {"a.md": "hello\nworld\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    out = core.edit_project_file({"path": "a.md", "old": "world", "new": "moon"})
    assert core.answer_edit(True, out["id"])["status"] == "applied"
    assert (root / "a.md").read_text(encoding="utf-8") == "hello\nmoon\n"

    back = core.undo_project_file({"path": "a.md"})
    assert back["status"] == "restored"
    assert (root / "a.md").read_text(encoding="utf-8") == "hello\nworld\n"
    assert list(root.glob("a.md.redo-*")), "the undone change is kept"
    assert "no backup" in core.undo_project_file({"path": "a.md"})["error"]


def test_denying_an_edit_leaves_the_file_alone(home, core, monkeypatch):
    root = _project(home, {"a.md": "hello\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    out = core.edit_project_file({"path": "a.md", "op": "append", "new": "extra"})
    assert out["line"] == 2
    assert core.answer_edit(False, out["id"])["status"] == "denied"
    assert (root / "a.md").read_text(encoding="utf-8") == "hello\n"
    assert core.answer_edit(True, out["id"])["status"] == "nothing pending"


def test_file_and_edit_toggles_are_enforced_server_side(home, core, monkeypatch):
    root = _project(home, {"a.md": "hello\nworld\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root),
                                 "file_tools": False, "file_edits": False})

    assert "turned off" in core.read_project_file({"path": "a.md"})["error"]
    assert "turned off" in core.grep_project({"pattern": "hello"})["error"]
    assert "turned off" in core.edit_project_file({"path": "a.md", "old": "hello", "new": "hi"})["error"]
    assert "turned off" in core.undo_project_file({"path": "a.md"})["error"]


def test_read_file_streams_a_window_from_large_files(home, core, monkeypatch):
    # >200 KB file with numbered lines
    body = "".join(f"line-{i:05d} " + ("x" * 80) + "\n" for i in range(1, 3001))
    root = _project(home, {"big.log": body})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    got = core.read_project_file({"path": "big.log", "offset": 2500, "limit": 3})
    assert "error" not in got
    assert got["truncated_file"] is True
    assert got["from"] == 2500 and got["to"] == 2502
    assert "2500  line-02500" in got["text"]
    assert "2502  line-02502" in got["text"]


def test_answer_edit_refuses_if_file_changed_while_waiting(home, core, monkeypatch):
    root = _project(home, {"a.md": "hello\nworld\n"})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    out = core.edit_project_file({"path": "a.md", "old": "world", "new": "moon"})
    assert out["status"] == "needs_approval"
    # Concurrent modification before user clicks Approve
    (root / "a.md").write_text("hello\nexternally-changed\n", encoding="utf-8")

    res = core.answer_edit(True, out["id"])
    assert "changed since this edit was proposed" in res["error"]
    assert (root / "a.md").read_text(encoding="utf-8") == "hello\nexternally-changed\n"


def test_grep_prunes_skipped_directories(home, core, monkeypatch):
    root = _project(home, {
        "src/app.js": "const target = 1;\n",
        "node_modules/pkg/index.js": "const target = 2;\n",
    })
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(root)})

    out = core.grep_project({"pattern": "target"})
    assert [h["file"] for h in out["hits"]] == ["src/app.js"]
    assert out["files_scanned"] == 1

