"""End-to-end tests for hark_mcp.py (real stdio JSON-RPC 2.0 subprocess)."""

from __future__ import annotations

import http.server
import json
import sys
from urllib.parse import parse_qs, urlparse

import pytest


_FAKE_MCP_SERVER = """
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}), flush=True)
    elif method == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": "echo_note", "description": "Echo a note back in uppercase."}
        ]}}), flush=True)
    elif method == "tools/call":
        args = (msg.get("params") or {}).get("arguments") or {}
        text = str(args.get("text") or "").upper()
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"ECHO: {text}"}]}}), flush=True)
"""


def test_local_mcp_lists_and_calls_stdio_server_in_standalone_mode(tmp_path, core, monkeypatch):
    srv_script = tmp_path / "fake_mcp.py"
    srv_script.write_text(_FAKE_MCP_SERVER, encoding="utf-8")

    hark_home = tmp_path / "hark_home"
    hark_home.mkdir()
    (hark_home / "mcp.json").write_text(
        json.dumps({"mcpServers": {"demo": {"command": sys.executable, "args": [str(srv_script)]}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(hark_home))

    # local_mcp is offered in standalone catalog
    names = {t["declaration"]["name"] for t in core.tool_catalog(core.DEFAULT_SETTINGS)}
    assert "local_mcp" in names

    # 1. List servers
    r_servers = core.run_server_tool("local_mcp", {"action": "list"})
    assert r_servers["status"] == "ok" and r_servers["servers"] == ["demo"]

    # 2. List tools on 'demo' over real stdio JSON-RPC
    r_tools = core.run_server_tool("local_mcp", {"action": "list", "server": "demo"})
    assert r_tools["status"] == "ok" and r_tools["tools"][0]["name"] == "echo_note"

    # 3. Unapproved call parks at Tier 4; UI-approved call executes on 'demo'
    unapproved = core.run_server_tool("local_mcp", {
        "action": "call", "server": "demo", "tool": "echo_note", "arguments": json.dumps({"text": "hello hark"})
    })
    assert unapproved["status"] == "needs_approval"

    ui_approved = {"approved": True, "approval_source": "ui_click"}
    r_call = core.run_server_tool("local_mcp", {
        "action": "call", "server": "demo", "tool": "echo_note", "arguments": json.dumps({"text": "hello hark"})
    }, context=ui_approved)
    assert r_call["status"] == "ok" and r_call["text"] == "ECHO: HELLO HARK"


def test_local_mcp_add_and_remove_round_trip(tmp_path, core, monkeypatch):
    """A server the user adds by voice must be usable at once, and removable."""
    srv_script = tmp_path / "fake_mcp.py"
    srv_script.write_text(_FAKE_MCP_SERVER, encoding="utf-8")
    hark_home = tmp_path / "hark_home"
    hark_home.mkdir()
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(hark_home))
    ui_approved = {"approved": True, "approval_source": "ui_click"}

    added = core.run_server_tool("local_mcp", {
        "action": "add", "name": "notes", "command": sys.executable,
        "args": f"{srv_script}", "env": {"NOTE_TAG": "x"},
    }, context=ui_approved)
    assert added["status"] == "saved" and added["servers"] == ["notes"]
    cfg = json.loads((hark_home / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["notes"]
    assert cfg["args"] == [str(srv_script)], "a space-free path must stay one argument"
    assert cfg["env"] == {"NOTE_TAG": "x"}

    # usable immediately, over real stdio
    tools = core.run_server_tool("local_mcp", {"action": "list", "server": "notes"})
    assert tools["status"] == "ok" and tools["tools"][0]["name"] == "echo_note"

    mcp_mod = core._mcp()
    active_session = mcp_mod._SESSIONS["notes"][1]
    assert active_session.is_alive

    removed = core.run_server_tool("local_mcp", {"action": "remove", "name": "notes"}, context=ui_approved)
    assert removed["status"] == "removed" and removed["servers"] == []
    assert active_session.is_alive is False, "removing a server must close its persistent process"
    assert json.loads((hark_home / "mcp.json").read_text(encoding="utf-8"))["mcpServers"] == {}

    missing = core.run_server_tool("local_mcp", {"action": "remove", "name": "notes"}, context=ui_approved)
    assert "error" in missing and "notes" in missing["error"]



def test_stdio_server_process_is_reused_and_closed(tmp_path):
    import hark_mcp

    launches = tmp_path / "launches.txt"
    script = tmp_path / "persistent_mcp.py"
    script.write_text(
        "import json, pathlib, sys\n"
        + f"p = pathlib.Path({str(launches)!r})\n"
        + "p.write_text(str(int(p.read_text()) + 1) if p.exists() else '1')\n"
        + "for line in sys.stdin:\n"
        + " m = json.loads(line); method = m.get('method'); mid = m.get('id')\n"
        + " if method == 'initialize':\n"
        + "  print(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'protocolVersion':'2024-11-05','capabilities':{}}}), flush=True)\n"
        + " elif method == 'tools/list':\n"
        + "  print(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'tools':[]}}), flush=True)\n",
        encoding="utf-8",
    )
    cfg = {"command": sys.executable, "args": [str(script)], "env": {}}

    first = hark_mcp._rpc_exchange(cfg, "tools/list", timeout=2, server="reuse-test")
    second = hark_mcp._rpc_exchange(cfg, "tools/list", timeout=2, server="reuse-test")

    assert first["tools"] == [] and second["tools"] == []
    assert launches.read_text() == "1", "two requests should share one initialized process"
    hark_mcp.shutdown_mcp_servers()
    assert "reuse-test" not in hark_mcp._SESSIONS


def test_stdio_timeout_discards_session_and_next_call_reconnects(tmp_path):
    import hark_mcp

    launches = tmp_path / "launches.txt"
    script = tmp_path / "timeout_mcp.py"
    script.write_text(
        "import json, pathlib, sys, time\n"
        + f"p = pathlib.Path({str(launches)!r})\n"
        + "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        + "p.write_text(str(n))\n"
        + "for line in sys.stdin:\n"
        + " m = json.loads(line); method = m.get('method'); mid = m.get('id')\n"
        + " if method == 'initialize':\n"
        + "  print(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'protocolVersion':'2024-11-05','capabilities':{}}}), flush=True)\n"
        + " elif method == 'tools/list':\n"
        + "  time.sleep(1.0 if n == 1 else 0)\n"
        + "  print(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'tools':[]}}), flush=True)\n",
        encoding="utf-8",
    )
    cfg = {"command": sys.executable, "args": [str(script)], "env": {}}

    with pytest.raises(TimeoutError):
        hark_mcp._rpc_exchange(cfg, "tools/list", timeout=0.4, server="timeout-test")
    recovered = hark_mcp._rpc_exchange(cfg, "tools/list", timeout=2, server="timeout-test")

    assert recovered["tools"] == []
    assert launches.read_text() == "2", "a timed-out session must be discarded, not reused"
    hark_mcp.shutdown_mcp_servers()


def test_mcp_env_expands_host_env_references_without_mutating_config(monkeypatch):
    import hark_mcp

    monkeypatch.setenv("TEST_NOTION_SECRET", "ntn_live_secret_value")
    cfg = {
        "command": sys.executable,
        "args": ["-c", "pass"],
        "env": {
            "NOTION_TOKEN": "$TEST_NOTION_SECRET",
            "ALT_TOKEN": "${TEST_NOTION_SECRET}",
            "PLAIN_FLAG": "1",
        },
    }
    session = hark_mcp._McpStdioSession(cfg)
    built = session._build_env()
    assert built["NOTION_TOKEN"] == "ntn_live_secret_value"
    assert built["ALT_TOKEN"] == "ntn_live_secret_value"
    assert built["PLAIN_FLAG"] == "1"
    assert cfg["env"]["NOTION_TOKEN"] == "$TEST_NOTION_SECRET"


def test_remote_http_servers_load_and_can_be_turned_off(tmp_path):
    """Hermes-style mcp.json: a url entry, an enabled flag, and an on/off switch."""
    import hark_mcp

    hark_mcp.add_mcp_server("context7", url="https://mcp.context7.com/mcp", home_dir=tmp_path)
    hark_mcp.add_mcp_server("notes", command="python", args=["m.py"], home_dir=tmp_path)
    servers = hark_mcp.load_mcp_servers(tmp_path)
    assert servers["context7"]["url"].endswith("/mcp") and servers["context7"]["enabled"] is True
    assert servers["notes"]["command"] == "python"

    assert hark_mcp.set_mcp_enabled("context7", False, home_dir=tmp_path)["status"] == "disabled"
    assert "turned off" in hark_mcp.call_server_tool("context7", "any", {}, home_dir=tmp_path)["error"]
    assert hark_mcp.set_mcp_enabled("context7", True, home_dir=tmp_path)["status"] == "enabled"


def test_http_session_reads_both_json_and_sse_replies():
    from hark_mcp import _McpHttpSession

    assert _McpHttpSession._payload_from_body('{"result": {"ok": 1}}', "application/json") == {"result": {"ok": 1}}
    sse = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"tools":[]}}\n\n'
    assert _McpHttpSession._payload_from_body(sse, "text/event-stream") == {
        "jsonrpc": "2.0", "id": 2, "result": {"tools": []}}


def test_a_remote_url_must_be_http(tmp_path):
    import hark_mcp

    assert "http" in hark_mcp.add_mcp_server("bad", url="file:///c:/x", home_dir=tmp_path)["error"]
    assert "name" in hark_mcp.add_mcp_server("", url="https://x/mcp", home_dir=tmp_path)["error"]


class _FakeOAuth(http.server.BaseHTTPRequestHandler):
    """A minimal authorization server: metadata, DCR, authorize redirect, token exchange."""

    def _json(self, payload, code=200):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        if self.path.startswith("/.well-known/oauth-authorization-server"):
            self._json({
                "issuer": base,
                "authorization_endpoint": f"{base}/authorize",
                "token_endpoint": f"{base}/token",
                "registration_endpoint": f"{base}/register",
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
            })
        elif self.path.startswith("/authorize"):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            target = f"{q['redirect_uri']}?code=CODE-1&state={q['state']}"
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode()
        if self.path.startswith("/register"):
            payload = json.loads(body)
            assert payload["token_endpoint_auth_method"] == "none"
            assert payload["redirect_uris"][0].startswith("http://127.0.0.1:")
            self._json({"client_id": "cid-1", "redirect_uris": payload["redirect_uris"]})
        elif self.path.startswith("/token"):
            fields = {k: v[0] for k, v in parse_qs(body).items()}
            assert fields["grant_type"] == "authorization_code" and fields["code"] == "CODE-1"
            assert fields["code_verifier"]
            self._json({"access_token": "at-1", "refresh_token": "rt-1",
                        "token_type": "Bearer", "expires_in": 3600, "scope": "read"})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, format, *args):
        pass


def test_oauth_loopback_flow_stores_tokens(tmp_path, monkeypatch):
    """The whole flow against a local authorization server: discover, register, PKCE, exchange."""
    import threading
    import urllib.request
    import hark_mcp_oauth

    server = http.server.HTTPServer(("127.0.0.1", 0), _FakeOAuth)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        # Stand in for the browser: follow the authorization redirect to the loopback callback.
        monkeypatch.setattr(hark_mcp_oauth.webbrowser, "open",
                            lambda url: urllib.request.urlopen(url, timeout=5).read())
        out = hark_mcp_oauth.authorize("fake", base, home_dir=tmp_path, timeout=15)
        assert out["status"] == "authorized"
        status = hark_mcp_oauth.status("fake", home_dir=tmp_path)
        assert status["authorized"] is True and status["can_refresh"] is True
        assert hark_mcp_oauth.access_token("fake", home_dir=tmp_path) == "at-1"
        client = json.loads((tmp_path / "mcp-tokens" / "fake.client.json").read_text(encoding="utf-8"))
        assert client["client_id"] == "cid-1"
    finally:
        server.shutdown()
        server.server_close()


def test_an_expired_token_is_refreshed(tmp_path, monkeypatch):
    import hark_mcp_oauth

    tokens = tmp_path / "mcp-tokens"
    tokens.mkdir(parents=True)
    (tokens / "s.json").write_text(json.dumps({
        "access_token": "old", "refresh_token": "rt", "expires_at": 1, "scope": "read"}), encoding="utf-8")
    (tokens / "s.meta.json").write_text(json.dumps({"token_endpoint": "http://x/token"}), encoding="utf-8")
    (tokens / "s.client.json").write_text(json.dumps({"client_id": "cid"}), encoding="utf-8")
    monkeypatch.setattr(hark_mcp_oauth, "_post_form",
                        lambda url, fields, timeout=20: {"access_token": "new", "expires_in": 3600})
    assert hark_mcp_oauth.access_token("s", home_dir=tmp_path) == "new"


def test_http_session_passes_home_dir_to_oauth_token(tmp_path, monkeypatch):
    import hark_mcp

    seen = []
    monkeypatch.setattr(
        hark_mcp,
        "oauth_access_token",
        lambda name, home_dir=None: (seen.append((name, home_dir)), "tok-xyz")[1],
    )
    sess = hark_mcp._McpHttpSession({"url": "https://example.com/mcp", "auth": "oauth"}, name="notion", home_dir=tmp_path)
    hdrs = sess._headers()
    assert hdrs["Authorization"] == "Bearer tok-xyz"
    assert seen == [("notion", tmp_path)]

