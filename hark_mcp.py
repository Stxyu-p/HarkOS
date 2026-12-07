"""Zero-dependency local MCP client (JSON-RPC 2.0 over stdio) for hark standalone mode.

Reads server definitions from the HARK user-data directory's ``mcp.json`` (or ``HARK_MCP_CONFIG``) using the standard
format::

    {
      "mcpServers": {
        "notes": {"command": "python", "args": ["my_mcp.py"], "env": {}}
      }
    }

Spawns a server on demand for ``tools/list`` or ``tools/call``, enforces a strict timeout,
and terminates the child process cleanly so no orphan processes linger.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from typing import Any, Optional

PROTOCOL_VERSION = "2024-11-05"
MAX_OUTPUT_CHARS = 6000


def mcp_config_path(home_dir: Optional[Path] = None) -> Path:
    raw = os.environ.get("HARK_MCP_CONFIG", "").strip()
    if raw:
        return Path(raw).expanduser()
    if home_dir is not None:
        base = Path(home_dir).expanduser()
    else:
        from hark_paths import resolve_user_paths
        base = resolve_user_paths().root
    return base / "mcp.json"


def load_mcp_servers(home_dir: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    path = mcp_config_path(home_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, cfg in servers.items():
        if isinstance(cfg, dict) and str(cfg.get("command") or "").strip():
            out[str(name)] = {
                "command": str(cfg["command"]).strip(),
                "args": [str(a) for a in (cfg.get("args") or []) if a is not None],
                "env": {str(k): str(v) for k, v in (cfg.get("env") or {}).items()} if isinstance(cfg.get("env"), dict) else {},
            }
    return out


def save_mcp_servers(servers: dict[str, dict[str, Any]], home_dir: Optional[Path] = None) -> Path:
    path = mcp_config_path(home_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def add_mcp_server(name: str, command: str, args: Optional[list[str]] = None,
                   env: Optional[dict[str, str]] = None, home_dir: Optional[Path] = None) -> dict[str, Any]:
    """Register (or replace) one stdio server in the active HARK user-data directory."""
    name = str(name or "").strip()
    command = str(command or "").strip()
    if not name or not command:
        return {"error": "A server needs a name and a command."}
    if isinstance(args, str):
        args = [part for part in args.replace(",", " ").split() if part]
    servers = load_mcp_servers(home_dir)
    servers[name] = {
        "command": command,
        "args": [str(a) for a in (args or []) if a is not None],
        "env": {str(k): str(v) for k, v in (env or {}).items()},
    }
    path = save_mcp_servers(servers, home_dir)
    return {"status": "saved", "server": name, "servers": sorted(servers), "config": str(path)}


def remove_mcp_server(name: str, home_dir: Optional[Path] = None) -> dict[str, Any]:
    name = str(name or "").strip()
    servers = load_mcp_servers(home_dir)
    if name not in servers:
        return {"error": f"No MCP server named '{name}'. Configured: {', '.join(sorted(servers)) or '(none)'}."}
    servers.pop(name)
    path = save_mcp_servers(servers, home_dir)
    return {"status": "removed", "server": name, "servers": sorted(servers), "config": str(path)}


def _rpc_exchange(
    cfg: dict[str, Any],
    method: str,
    params: Optional[dict[str, Any]] = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Run initialize -> notifications/initialized -> <method> over a stdio MCP server."""
    argv = [cfg["command"], *cfg.get("args", [])]
    env = {**os.environ, **(cfg.get("env") or {})}
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "hark-standalone", "version": "1.0"},
        },
    }
    inited_notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    call_req = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}}

    payload = (
        json.dumps(init_req) + "\n"
        + json.dumps(inited_notif) + "\n"
        + json.dumps(call_req) + "\n"
    )
    try:
        stdout, stderr = proc.communicate(payload, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise TimeoutError(f"MCP server '{cfg['command']}' timed out after {timeout}s.") from None

    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("id") == 2:
            if "error" in msg:
                err = msg["error"]
                raise RuntimeError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
            return msg.get("result") if isinstance(msg.get("result"), dict) else {"result": msg.get("result")}

    detail = (stderr or "").strip()[:240]
    raise RuntimeError(f"No JSON-RPC response from MCP server.{f' ({detail})' if detail else ''}")


def list_server_tools(server: str, home_dir: Optional[Path] = None, timeout: float = 12.0) -> dict[str, Any]:
    servers = load_mcp_servers(home_dir)
    if not server:
        return {"status": "ok", "servers": sorted(servers.keys()), "config": str(mcp_config_path(home_dir))}
    cfg = servers.get(server)
    if not cfg:
        return {"error": f"Unknown MCP server '{server}'. Configured: {', '.join(sorted(servers)) or '(none)'}."}
    try:
        res = _rpc_exchange(cfg, "tools/list", {}, timeout=timeout)
    except Exception as exc:
        return {"error": f"Could not list tools on '{server}': {exc}"}
    tools = [
        {"name": str(t.get("name") or ""), "description": str(t.get("description") or "")[:160]}
        for t in (res.get("tools") or [])[:40]
        if isinstance(t, dict) and t.get("name")
    ]
    return {"status": "ok", "server": server, "tools": tools, "count": len(tools)}


def call_server_tool(
    server: str,
    tool: str,
    arguments: Optional[dict[str, Any]] = None,
    home_dir: Optional[Path] = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    servers = load_mcp_servers(home_dir)
    cfg = servers.get(server)
    if not cfg:
        return {"error": f"Unknown MCP server '{server}'. Configured: {', '.join(sorted(servers)) or '(none)'}."}
    if not tool:
        return {"error": "tool name is required."}
    try:
        res = _rpc_exchange(cfg, "tools/call", {"name": tool, "arguments": arguments or {}}, timeout=timeout)
    except Exception as exc:
        return {"error": f"MCP tool '{server}/{tool}' failed: {exc}"}
    # Extract readable text from standard MCP content array.
    content = res.get("content")
    if isinstance(content, list):
        texts = [str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        combined = "\n".join(t for t in texts if t).strip()
        if combined:
            clipped = combined[:MAX_OUTPUT_CHARS] + (" …[truncated]" if len(combined) > MAX_OUTPUT_CHARS else "")
            return {"status": "error" if res.get("isError") else "ok", "server": server, "tool": tool, "text": clipped}
    raw = json.dumps(res, ensure_ascii=False, default=str)
    if len(raw) > MAX_OUTPUT_CHARS:
        raw = raw[:MAX_OUTPUT_CHARS] + " …[truncated]"
    return {"status": "error" if res.get("isError") else "ok", "server": server, "tool": tool, "result": raw}
