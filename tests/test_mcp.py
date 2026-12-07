"""End-to-end tests for hark_mcp.py (real stdio JSON-RPC 2.0 subprocess)."""

from __future__ import annotations

import json
import sys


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

    removed = core.run_server_tool("local_mcp", {"action": "remove", "name": "notes"}, context=ui_approved)
    assert removed["status"] == "removed" and removed["servers"] == []
    assert json.loads((hark_home / "mcp.json").read_text(encoding="utf-8"))["mcpServers"] == {}

    missing = core.run_server_tool("local_mcp", {"action": "remove", "name": "notes"}, context=ui_approved)
    assert "error" in missing and "notes" in missing["error"]
