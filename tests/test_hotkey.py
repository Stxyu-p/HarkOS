"""Tests for hark.tools.hotkey and standalone CommandBus endpoints."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient


def _load(name: str, filename: str):
    path = Path(__file__).resolve().parent.parent / filename
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parse_hotkey_supports_modifiers_letters_and_special_keys():
    hk = _load("hark_hotkey_t", "hark/tools/hotkey.py")

    mods, vk = hk.parse_hotkey("alt+shift+h")
    assert mods == (hk.MOD_NOREPEAT | hk.MOD_ALT | hk.MOD_SHIFT)
    assert vk == ord("H")

    mods2, vk2 = hk.parse_hotkey("ctrl+alt+space")
    assert mods2 == (hk.MOD_NOREPEAT | hk.MOD_CONTROL | hk.MOD_ALT)
    assert vk2 == 0x20

    mods3, vk3 = hk.parse_hotkey("ctrl+f9")
    assert vk3 == 0x78 and (mods3 & hk.MOD_CONTROL)

    with pytest.raises(ValueError, match="at least one modifier"):
        hk.parse_hotkey("h")
    with pytest.raises(ValueError, match="Unknown modifier"):
        hk.parse_hotkey("hyper+h")
    with pytest.raises(ValueError, match="Unsupported key"):
        hk.parse_hotkey("alt+banana")


def test_command_bus_monotonic_seq_and_serve_endpoints(tmp_path, monkeypatch):
    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps({"keys": ["hk-key-1"]}), encoding="utf-8")
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(tmp_path / "hark_home"))
    monkeypatch.setenv("HARK_KEYS_PATH", str(keys_file))

    serve = _load("hark_serve_hk_t", "hark_serve.py")
    client = TestClient(serve.create_app(), client=("127.0.0.1", 50010))
    import re
    index = client.get("/")
    token = re.search(r'<meta\s+name="hark-ui-token"\s+content="([^"]+)"', index.text)
    assert token is not None
    client.headers.update({"X-Hark-UI-Token": token.group(1), "Origin": "http://127.0.0.1:7865"})

    r0 = client.get("/api/plugins/hark/commands?since=0").json()
    base = r0["seq"]

    p1 = client.post("/api/plugins/hark/commands", json={"action": "toggle_call"})
    assert p1.status_code == 200 and p1.json()["command"]["action"] == "toggle_call"

    p2 = client.post("/api/plugins/hark/commands", json={"action": "toggle_mute"})
    assert p2.status_code == 200

    bad = client.post("/api/plugins/hark/commands", json={"action": "explode"})
    assert bad.status_code == 400

    polled = client.get(f"/api/plugins/hark/commands?since={base}").json()
    assert [c["action"] for c in polled["commands"]] == ["toggle_call", "toggle_mute"]
    assert polled["seq"] == base + 2

    # Subsequent poll with latest seq returns empty list
    again = client.get(f"/api/plugins/hark/commands?since={polled['seq']}").json()
    assert again["commands"] == []
