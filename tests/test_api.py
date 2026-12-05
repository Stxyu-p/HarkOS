"""The dashboard routes, mounted on a bare FastAPI app (no Hermes server is started)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


def _client():
    spec = importlib.util.spec_from_file_location("hark_plugin_api_test", ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = FastAPI()
    app.include_router(module.router, prefix="/api/plugins/hark")
    return TestClient(app)


def test_too_many_call_starts_in_a_minute_is_429(home):
    c = _client()
    for _ in range(20):
        assert c.post("/api/plugins/hark/session", json={}).status_code == 412
    assert c.post("/api/plugins/hark/session", json={}).status_code == 429


def test_log_accepts_a_batch(home):
    c = _client()
    body = {"events": [{"event": "tool.start", "tool": "read_file"}, {"event": "tool.end", "tool": "read_file", "status": "ok"}]}
    r = c.post("/api/plugins/hark/log", json=body)
    assert r.status_code == 200 and r.json()["count"] == 2
    lines = (home.path / "hark" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines[-2:]] == ["tool.start", "tool.end"]


def test_log_survives_a_broken_payload(home):
    """A malformed event must be recorded or dropped, never a 500 on the call's event loop."""
    c = _client()
    r = c.post("/api/plugins/hark/log", json={"event": "tool.end", "tool": "read_file", "ms": "soon",
                                              "args": {"nested": object.__name__}})
    assert r.status_code == 200 and r.json()["ok"] is True
    lines = (home.path / "hark" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines and json.loads(lines[-1])["tool"] == "read_file"
    assert "ms" not in json.loads(lines[-1])


def test_status_without_key(home):
    body = _client().get("/api/plugins/hark/status").json()
    assert body["configured"] is False and body["model"] == "gemini-3.8-live"
    assert {p["id"] for p in body["personas"]} >= {"hermes", "concise"}


def test_session_without_key_is_412(home):
    r = _client().post("/api/plugins/hark/session", json={})
    assert r.status_code == 412


def test_server_tool_routes(home):
    c = _client()
    r = c.post("/api/plugins/hark/tool", json={"name": "nope", "args": {}}).json()
    assert r["ok"] is False
    r = c.post("/api/plugins/hark/tool", json={"name": "recall_memory", "args": {"query": "anything"}}).json()
    assert r["ok"] is True and "builtin" in r["result"]
    assert c.post("/api/plugins/hark/tool", json={"name": "recall_memory", "args": "x"}).status_code == 400


def test_thread_rejects_bad_ids(home):
    assert _client().get("/api/plugins/hark/thread/..%2F..%2Fx").status_code == 404


def test_a_real_calls_tool_choice_is_recorded(home, caplog):
    """The scorecard for a live call comes from this line, so it must reach the log."""
    import logging

    with caplog.at_level(logging.INFO):
        r = _client().post("/api/plugins/hark/log",
                           json={"name": "recall_memory", "args": {"query": "ฟอนต์"}}).json()
    assert r["ok"] is True
    assert any("tool call recall_memory" in rec.getMessage() for rec in caplog.records)


def test_every_event_lands_in_a_json_line(home):
    """A real call is measured from these lines: one JSON object per event, nothing guessed."""
    import json

    c = _client()
    c.post("/api/plugins/hark/log", json={"event": "tool.end", "tool": "ask_hermes",
                                          "status": "ok", "ms": 1234, "job": "d3"})
    path = home.path / "hark" / "events.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows[-1]["event"] == "tool.end" and rows[-1]["tool"] == "ask_hermes"
    assert rows[-1]["ms"] == 1234 and rows[-1]["job"] == "d3" and rows[-1]["status"] == "ok"

    c.post("/api/plugins/hark/log", json={"event": "turn.end", "ms": 2600,
                                          "first_audio_ms": 480, "tool_wait_ms": 1100})
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows[-1]["event"] == "turn.end" and rows[-1]["first_audio_ms"] == 480
    assert rows[-1]["tool_wait_ms"] == 1100


def test_settings_are_writable_but_only_the_ones_on_the_list(home):
    c = _client()
    r = c.post("/api/plugins/hark/settings", json={"memory_provider": "native"})
    assert r.status_code == 200 and r.json()["settings"]["memory_provider"] == "native"
    assert c.post("/api/plugins/hark/settings", json={"api_key": "x"}).status_code == 400
    assert c.post("/api/plugins/hark/settings", json={"memory_provider": "wat"}).status_code == 400
    assert c.post("/api/plugins/hark/settings", json={"voice": 7}).status_code == 400


def test_a_persona_can_be_added_and_removed_from_the_screen(home):
    c = _client()
    r = c.post("/api/plugins/hark/persona", json={"name": "Pilot", "style": "Short, dry, no filler."})
    assert r.status_code == 200 and "pilot" in r.json()["settings"]["custom_personas"]
    assert {p["id"] for p in c.get("/api/plugins/hark/status").json()["personas"]} >= {"pilot", "mika"}
    assert c.post("/api/plugins/hark/persona", json={"name": "hermes", "style": "x"}).status_code == 400
    assert c.delete("/api/plugins/hark/persona/pilot").status_code == 200
    assert "pilot" not in c.get("/api/plugins/hark/status").json()["settings"]["custom_personas"]


def test_memory_reports_what_it_will_use(home):
    body = _client().get("/api/plugins/hark/memory").json()
    assert body["effective"] in {"auto", "native", "memcore", "off"} or body["effective"] == "native"
    assert set(body["options"]) == {"auto", "native", "memcore", "off"}
    assert body["project"] == "default"
