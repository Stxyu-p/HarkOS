"""The dashboard routes, mounted on the bare stdlib router (no Hermes server is started)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def api_client(serve_router):
    """A real-socket client over a fresh hark_api router load (module isolation)."""
    spec = importlib.util.spec_from_file_location("hark_plugin_api_test", ROOT / "hark_api.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return serve_router(module)


def test_too_many_call_starts_in_a_minute_is_429(home, api_client):
    c = api_client
    for _ in range(20):
        assert c.post("/api/plugins/hark/session", json={}).status_code == 412
    assert c.post("/api/plugins/hark/session", json={}).status_code == 429


def test_log_accepts_a_batch(home, api_client):
    c = api_client
    body = {"events": [{"event": "tool.start", "tool": "read_file"}, {"event": "tool.end", "tool": "read_file", "status": "ok"}]}
    r = c.post("/api/plugins/hark/log", json=body)
    assert r.status_code == 200 and r.json()["count"] == 2
    lines = (home.path / "hark" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines[-2:]] == ["tool.start", "tool.end"]


def test_log_survives_a_broken_payload(home, api_client):
    """A malformed event must be recorded or dropped, never a 500 on the call's event loop."""
    c = api_client
    r = c.post("/api/plugins/hark/log", json={"event": "tool.end", "tool": "read_file", "ms": "soon",
                                              "args": {"nested": object.__name__}})
    assert r.status_code == 200 and r.json()["ok"] is True
    lines = (home.path / "hark" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines and json.loads(lines[-1])["tool"] == "read_file"
    assert "ms" not in json.loads(lines[-1])


def test_log_keeps_a_reason_code_but_never_the_text(home, api_client):
    """23/23 real failures logged no reason at all, so a broken tool could not be diagnosed."""
    c = api_client
    c.post("/api/plugins/hark/log", json={
        "event": "tool.end", "tool": "files", "status": "error",
        "detail": "Path is outside the allowed roots: /private/report.txt",
    })
    raw = (home.path / "hark" / "events.jsonl").read_text(encoding="utf-8")
    row = json.loads(raw.splitlines()[-1])
    assert row["code"] == "path_refused"
    assert "/private/report.txt" not in raw and "detail" not in row
    # a later append must not strip the code back out
    c.post("/api/plugins/hark/log", json={"event": "turn.end", "ms": 1200})
    row = json.loads((home.path / "hark" / "events.jsonl").read_text(encoding="utf-8").splitlines()[-2])
    assert row["code"] == "path_refused"


def test_status_without_key(home, api_client):
    body = api_client.get("/api/plugins/hark/status").json()
    assert body["configured"] is False and body["model"] == "gemini-4-live"
    assert {p["id"] for p in body["personas"]} >= {"concise"}


def test_session_without_key_is_412(home, api_client):
    r = api_client.post("/api/plugins/hark/session", json={})
    assert r.status_code == 412


def test_server_tool_routes(home, api_client):
    c = api_client
    r = c.post("/api/plugins/hark/tool", json={"name": "nope", "args": {}}).json()
    assert r["ok"] is False
    r = c.post("/api/plugins/hark/tool", json={"name": "recall_memory", "args": {"query": "anything"}}).json()
    assert r["ok"] is True and "builtin" in r["result"]
    assert c.post("/api/plugins/hark/tool", json={"name": "recall_memory", "args": "x"}).status_code == 400


def test_thread_rejects_bad_ids(home, api_client):
    assert api_client.get("/api/plugins/hark/thread/..%2F..%2Fx").status_code == 404


def test_a_real_calls_tool_choice_is_recorded(home, caplog, api_client):
    """The scorecard for a live call comes from this line, so it must reach the log."""
    import logging

    with caplog.at_level(logging.INFO):
        r = api_client.post("/api/plugins/hark/log",
                           json={"name": "recall_memory", "args": {"query": "ฟอนต์"}}).json()
    assert r["ok"] is True
    assert any("tool call recall_memory" in rec.getMessage() for rec in caplog.records)


def test_every_event_lands_in_a_json_line(home, api_client):
    """A real call is measured from these lines: one JSON object per event, nothing guessed."""
    import json

    c = api_client
    c.post("/api/plugins/hark/log", json={"event": "tool.end", "tool": "mission",
                                          "status": "ok", "ms": 1234, "job": "d3"})
    path = home.path / "hark" / "events.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows[-1]["event"] == "tool.end" and rows[-1]["tool"] == "mission"
    assert rows[-1]["ms"] == 1234 and rows[-1]["job"] == "d3" and rows[-1]["status"] == "ok"

    c.post("/api/plugins/hark/log", json={"event": "turn.end", "ms": 2600,
                                          "first_audio_ms": 480, "tool_wait_ms": 1100})
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows[-1]["event"] == "turn.end" and rows[-1]["first_audio_ms"] == 480
    assert rows[-1]["tool_wait_ms"] == 1100


def test_settings_are_writable_but_only_the_ones_on_the_list(home, api_client):
    c = api_client
    r = c.post("/api/plugins/hark/settings", json={"memory_provider": "native"})
    assert r.status_code == 200 and r.json()["settings"]["memory_provider"] == "native"
    assert c.post("/api/plugins/hark/settings", json={"api_key": "x"}).status_code == 400
    assert c.post("/api/plugins/hark/settings", json={"memory_provider": "wat"}).status_code == 400
    assert c.post("/api/plugins/hark/settings", json={"voice": 7}).status_code == 400


def test_a_persona_can_be_added_and_removed_from_the_screen(home, api_client):
    c = api_client
    r = c.post("/api/plugins/hark/persona", json={"name": "Pilot", "style": "Short, dry, no filler."})
    assert r.status_code == 200 and "pilot" in r.json()["settings"]["custom_personas"]
    assert {p["id"] for p in c.get("/api/plugins/hark/status").json()["personas"]} >= {"pilot", "mika"}
    assert c.post("/api/plugins/hark/persona", json={"name": "concise", "style": "x"}).status_code == 400
    assert c.delete("/api/plugins/hark/persona/pilot").status_code == 200
    assert "pilot" not in c.get("/api/plugins/hark/status").json()["settings"]["custom_personas"]


def test_memory_reports_what_it_will_use(home, api_client):
    body = api_client.get("/api/plugins/hark/memory").json()
    assert body["effective"] in {"auto", "native", "memcore", "off"} or body["effective"] == "native"
    assert set(body["options"]) == {"auto", "native", "memcore", "off"}
    assert body["project"] == "default"



def test_memory_inventory_is_read_only_and_reports_ownership(home, api_client):
    (home.path / "memories" / "MEMORY.md").write_text("do not expose this text", encoding="utf-8")
    response = api_client.get("/api/plugins/hark/memory/inventory")
    assert response.status_code == 200
    payload = response.json()
    assert payload["schema_version"] == 1
    stores = {item["id"]: item for item in payload["stores"]}
    assert stores["native-files"]["owner"] == "HARK profile"
    assert stores["hark-continuity"]["owner"] == "HARK profile"
    assert stores["hark-events"]["hark_capabilities"]["delete"] is True
    assert "hermes-native" not in stores and "hermes-conversations" not in stores
    assert "do not expose this text" not in response.text

def test_log_never_persists_tool_arguments_or_logs_values(home, caplog, api_client):
    import logging

    c = api_client
    secret = "private-user-content-DO-NOT-STORE"
    with caplog.at_level(logging.INFO):
        response = c.post("/api/plugins/hark/log", json={
            "event": "tool.call",
            "tool": "write_file",
            "args": {"path": "/private/report.txt", "content": secret},
            "detail": secret,
        })
    assert response.status_code == 200
    event_file = home.path / "hark" / "events.jsonl"
    raw = event_file.read_text(encoding="utf-8")
    assert secret not in raw
    assert "/private/report.txt" not in raw
    row = json.loads(raw.splitlines()[-1])
    assert "args" not in row
    assert "detail" not in row
    assert secret not in caplog.text


def test_privacy_status_reports_only_hark_owned_activity_files(home, api_client):
    (home.path / "hark").mkdir(exist_ok=True)
    (home.path / "hark" / "events.jsonl").write_text('{"event":"tool.end"}\n', encoding="utf-8")
    (home.path / "sessions.jsonl").write_text('{"summary":"private"}\n', encoding="utf-8")

    response = api_client.get("/api/plugins/hark/privacy/data")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    names = {item["name"] for item in payload["files"]}
    assert names == {"events.jsonl", "sessions.jsonl"}
    assert all(item["size_bytes"] > 0 for item in payload["files"])


def test_privacy_export_contains_activity_and_continuity_without_config_or_keys(home, api_client):
    import io
    import zipfile

    (home.path / "hark").mkdir(exist_ok=True)
    (home.path / "hark" / "events.jsonl").write_text('{"event":"tool.end"}\n', encoding="utf-8")
    (home.path / "sessions.jsonl").write_text('{"summary":"my call"}\n', encoding="utf-8")
    (home.path / "config.yaml").write_text("api_key: must-not-export\n", encoding="utf-8")

    response = api_client.get("/api/plugins/hark/privacy/export")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        assert names == {"events.jsonl", "sessions.jsonl", "README.txt"}
        assert b"my call" in archive.read("sessions.jsonl")
        assert b"must-not-export" not in b"".join(archive.read(name) for name in names)


def test_privacy_clear_deletes_only_hark_activity_files(home, api_client):
    (home.path / "hark").mkdir(exist_ok=True)
    events = home.path / "hark" / "events.jsonl"
    continuity = home.path / "sessions.jsonl"
    config = home.path / "config.yaml"
    events.write_text('{"event":"tool.end"}\n', encoding="utf-8")
    continuity.write_text('{"summary":"my call"}\n', encoding="utf-8")
    config.write_text("keep: true\n", encoding="utf-8")

    response = api_client.delete("/api/plugins/hark/privacy/activity")
    assert response.status_code == 200
    assert response.json()["deleted"] == ["events.jsonl", "sessions.jsonl"]
    assert not events.exists()
    assert not continuity.exists()
    assert config.read_text(encoding="utf-8") == "keep: true\n"


def test_privacy_export_fails_closed_when_legacy_log_cannot_be_sanitized(home, monkeypatch, api_client):
    import hark_privacy

    (home.path / "hark").mkdir(exist_ok=True)
    (home.path / "hark" / "events.jsonl").write_text('{"args":"private"}\\n', encoding="utf-8")
    def fail_sanitize(_path):
        raise PermissionError("cannot rewrite legacy log")
    monkeypatch.setattr(hark_privacy, "sanitize_event_log", fail_sanitize)
    response = api_client.get("/api/plugins/hark/privacy/export")
    assert response.status_code == 503
    assert b"private" not in response.content


def test_app_mode_persists_and_dictate_status_exposes_isolated_mode(home, api_client):
    client = api_client
    r_save = client.post("/api/plugins/hark/settings", json={"app_mode": "dictate", "dictate_default_mode": "verbatim"})
    assert r_save.status_code == 200

    st = client.get("/api/plugins/hark/dictate/status")
    assert st.status_code == 200
    data = st.json()
    assert data["app_mode"] == "dictate"
    assert data["default_mode"] == "verbatim"

    bad = client.post("/api/plugins/hark/settings", json={"app_mode": "invalid"})
    assert bad.status_code == 400


def test_dictate_toggle_preserves_selected_mode_when_omitted(home, monkeypatch, serve_router):
    spec = importlib.util.spec_from_file_location("hark_plugin_api_dictate_test", ROOT / "hark_api.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = serve_router(module)

    class FakeRecorder:
        def __init__(self):
            self.is_recording = False

        def start(self):
            self.is_recording = True

    core_mod = module._core()
    eng = core_mod.get_dictate_engine()
    monkeypatch.setattr(eng, "recorder", FakeRecorder())
    monkeypatch.setattr(core_mod, "_DICTATE_MODE", "verbatim")

    res = client.post("/api/plugins/hark/dictate/toggle", json={})
    assert res.status_code == 200
    payload = res.json()
    assert payload["recording"] is True
    assert payload["mode"] == "verbatim"


def test_hotkey_dictate_uses_server_mode_without_forcing_smart(home, core, monkeypatch):
    import hark_serve

    seen = {}
    monkeypatch.setattr(core, "_DICTATE_MODE", "verbatim")

    class FakeApi:
        def _core(self):
            return core

        def _toggle_dictate_sync(self, c, mode, auto_paste):
            seen["mode"] = mode
            seen["auto_paste"] = auto_paste
            return {"ok": True}

    hark_serve._handle_hotkey_action("toggle_dictate", FakeApi())
    for _ in range(40):
        if "auto_paste" in seen:
            break
        import time
        time.sleep(0.02)
    assert seen == {"mode": None, "auto_paste": True}
