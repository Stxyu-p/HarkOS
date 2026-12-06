"""Tests for hark_host.py and hark_serve.py — Standalone mode + Native Hermes Bridge."""

from __future__ import annotations

import json
from pathlib import Path
from fastapi.testclient import TestClient


def test_standalone_settings_and_key_pool_work_without_hermes(tmp_path, core, monkeypatch):
    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps({"keys": ["standalone-key-1", "standalone-key-2"]}), encoding="utf-8")
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(tmp_path / "hark_home"))
    monkeypatch.setenv("HARK_KEYS_PATH", str(keys_file))

    assert core._host().mode() == "standalone"
    key, source = core.resolve_api_key()
    assert key == "standalone-key-1" and source == "key_pool"

    saved = core.save_settings({"voice": "Puck", "desktop_tools": True, "screen_look": True})
    assert saved["voice"] == "Puck" and saved["screen_look"] is True
    cfg_file = tmp_path / "hark_home" / "config.json"
    assert cfg_file.is_file()
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["voice"] == "Puck"


def test_standalone_catalog_omits_hermes_tools_and_keeps_universal_tools(tmp_path, core, monkeypatch):
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(tmp_path / "hark_home"))

    names = {t["declaration"]["name"] for t in core.tool_catalog({**core.DEFAULT_SETTINGS, "screen_look": True})}
    # Hermes-only tools are cleanly omitted
    for hermes_tool in ("ask_hermes", "check_hermes", "list_threads", "list_mcp_tools", "agents_overview", "search_conversations"):
        assert hermes_tool not in names
    # Universal desktop, web, reader, file, vision, memory, and call tools are present
    for local_tool in ("desktop_open", "media_control", "read_aloud", "desktop_context", "set_timer",
                       "ask_web", "read_file", "edit_line", "look", "recall_memory", "remember", "end_call"):
        assert local_tool in names

    inst = core.build_system_instruction(core.DEFAULT_SETTINGS, persona="hermes", context={})
    assert "lightweight standalone mode" in inst


def test_standalone_never_tells_the_voice_to_delegate_to_hermes(tmp_path, core, monkeypatch):
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(tmp_path / "hark_home"))

    inst = core.build_system_instruction(core.DEFAULT_SETTINGS, persona="hermes", context={})
    assert "ask_hermes" not in inst and "[Hermes update]" not in inst
    assert "Tier 0 (auto-run immediately, no confirmation)" in inst
    assert "3-tier autonomy" in inst

    monkeypatch.setenv("HARK_STANDALONE", "0")
    hosted = core.build_system_instruction(core.DEFAULT_SETTINGS, persona="hermes", context={})
    assert "ask_hermes" in hosted and "[Hermes update]" in hosted


def test_hark_serve_app_serves_console_engine_and_status(tmp_path, monkeypatch):
    import importlib.util

    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps({"keys": ["serve-key-1"]}), encoding="utf-8")
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(tmp_path / "hark_home"))
    monkeypatch.setenv("HARK_KEYS_PATH", str(keys_file))

    serve_path = Path(__file__).resolve().parent.parent / "hark_serve.py"
    spec = importlib.util.spec_from_file_location("hark_serve_test", serve_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    client = TestClient(mod.create_app())
    r_index = client.get("/")
    assert r_index.status_code == 200 and "hark · Voice Secretary" in r_index.text
    assert "/app.css" in r_index.text and "/app.js" in r_index.text
    assert "app-shell" in r_index.text and "cmdkBackdrop" in r_index.text and "view-tools" in r_index.text

    r_app_css = client.get("/app.css")
    assert r_app_css.status_code == 200 and ".app-shell" in r_app_css.text

    r_app_js = client.get("/app.js")
    assert r_app_js.status_code == 200 and "createGeminiLiveEngine" in r_app_js.text

    r_css = client.get("/style.css")
    assert r_css.status_code == 200 and ".hark-page" in r_css.text

    r_fav = client.get("/favicon.svg")
    assert r_fav.status_code == 200 and "<svg" in r_fav.text

    r_js = client.get("/engine.js")
    assert r_js.status_code == 200 and "createGeminiLiveEngine" in r_js.text

    r_status = client.get("/api/plugins/hark/status")
    assert r_status.status_code == 200
    body = r_status.json()
    assert body["ok"] is True
    assert body["host_mode"] == "standalone"
    assert body["configured"] is True
    assert body["pool"]["keys"] == 1
