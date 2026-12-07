"""Wave 1 Task 9 tests: Settings enum parity, Studio popover chips, MCP single-retry reconnect & runtime extras."""

import pathlib
import subprocess
import hark_core

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_settings_js_enums_match_backend_exactly():
    src = (ROOT / "src/standalone/js/views/settings.js").read_text(encoding="utf-8")
    assert "id: 'direct'" not in src
    for bad in ("affectionate", "direct", "razor", "expressive", "witty"):
        assert f"'{bad}'" not in src
    for axis_key, allowed in (
        ("persona_warmth", hark_core.PERSONA_WARMTH),
        ("persona_pushback", hark_core.PERSONA_PUSHBACK),
        ("persona_verbosity", hark_core.PERSONA_VERBOSITY),
        ("persona_playfulness", hark_core.PERSONA_PLAYFULNESS),
    ):
        assert axis_key in src
        for val in allowed:
            assert f"'{val}'" in src
    assert "advancedOpen" in src
    # Important #2: app_mode options must use { id } (not { value }) so selectRow renders valid options
    assert "{ id: 'assistant'" in src and "{ id: 'dictate'" in src


def test_studio_replaces_native_select_dropdowns_with_popover_chips():
    html = (ROOT / "src/standalone/index.html").read_text(encoding="utf-8")
    assert '<select class="dock-select' not in html
    assert 'id="studioChipBar"' in html
    for rel in ("src/standalone/js/views/studio.js", "src/standalone/js/views/settings.js"):
        proc = subprocess.run(["node", "--check", str(ROOT / rel)], capture_output=True, text=True)
        assert proc.returncode == 0, f"{rel}: {proc.stderr}"


def test_mcp_rpc_exchange_retries_once_after_connection_loss(monkeypatch):
    import hark_mcp
    attempts = {"n": 0}

    class FakeSession:
        is_alive = True
        def request(self, method, params=None, timeout=15.0):
            attempts["n"] += 1
            if attempts["n"] == 1:
                self.is_alive = False
                raise RuntimeError("MCP server connection was lost.")
            return {"tools": [{"name": "ping"}]}
        def close(self):
            self.is_alive = False

    sessions = [FakeSession(), FakeSession()]
    monkeypatch.setattr(hark_mcp, "_session_for", lambda server, cfg: sessions[min(attempts["n"], 1)])
    monkeypatch.setattr(hark_mcp, "_close_session", lambda server: None)
    out = hark_mcp._rpc_exchange({"command": "echo"}, "tools/list", {}, server="demo")
    assert attempts["n"] == 2
    assert out["tools"][0]["name"] == "ping"
