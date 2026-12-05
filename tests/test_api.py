"""The dashboard routes, mounted on a bare FastAPI app (no Hermes server is started)."""

from __future__ import annotations

import importlib.util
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
