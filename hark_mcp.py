"""Zero-dependency MCP client for hark standalone mode: JSON-RPC 2.0 over stdio and streamable HTTP.

Reads server definitions from the HARK user-data directory's ``mcp.json`` (or ``HARK_MCP_CONFIG``)
using the same shape Hermes uses::

    {
      "mcpServers": {
        "notes":    {"command": "python", "args": ["my_mcp.py"], "env": {}, "enabled": true},
        "context7": {"url": "https://mcp.context7.com/mcp", "enabled": true},
        "canva":    {"url": "https://mcp.canva.com/mcp", "auth": "oauth", "enabled": false}
      }
    }

Keeps one initialized session per configured server, serializes requests, enforces per-call
timeouts, and shuts sessions down when configuration changes or the host exits.
"""

from __future__ import annotations

import atexit
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Optional
import urllib.error
import urllib.request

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
    """Every configured server, stdio (command) or HTTP (url), with its enabled flag."""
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
        if not isinstance(cfg, dict):
            continue
        command = str(cfg.get("command") or "").strip()
        url = str(cfg.get("url") or "").strip()
        if not command and not url:
            continue
        entry: dict[str, Any] = {"enabled": cfg.get("enabled", True) is not False}
        if command:
            entry["command"] = command
            entry["args"] = [str(a) for a in (cfg.get("args") or []) if a is not None]
            entry["env"] = ({str(k): str(v) for k, v in cfg["env"].items()}
                            if isinstance(cfg.get("env"), dict) else {})
        else:
            entry["url"] = url
            entry["auth"] = str(cfg.get("auth") or "").strip().lower()
            entry["headers"] = ({str(k): str(v) for k, v in cfg["headers"].items()}
                                if isinstance(cfg.get("headers"), dict) else {})
        out[str(name)] = entry
    return out


def enabled_mcp_servers(home_dir: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    return {n: c for n, c in load_mcp_servers(home_dir).items() if c.get("enabled", True)}


def set_mcp_enabled(name: str, enabled: bool, home_dir: Optional[Path] = None) -> dict[str, Any]:
    """Turn one server on or off without deleting it (Hermes-style ``enabled``)."""
    name = str(name or "").strip()
    servers = load_mcp_servers(home_dir)
    if name not in servers:
        return {"error": f"No MCP server named '{name}'. Configured: {', '.join(sorted(servers)) or '(none)'}."}
    servers[name] = {**servers[name], "enabled": bool(enabled)}
    save_mcp_servers(servers, home_dir)
    if not enabled:
        _close_session(name)
    return {"status": "enabled" if enabled else "disabled", "server": name,
            "servers": sorted(n for n, c in servers.items() if c.get("enabled", True))}


def save_mcp_servers(servers: dict[str, dict[str, Any]], home_dir: Optional[Path] = None) -> Path:
    path = mcp_config_path(home_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def mcp_tokens_dir(home_dir: Optional[Path] = None) -> Path:
    """Where OAuth tokens live: <profile>/mcp-tokens, the same layout Hermes uses."""
    if home_dir is not None:
        base = Path(home_dir).expanduser()
    else:
        from hark_paths import resolve_user_paths
        base = resolve_user_paths().root
    return base / "mcp-tokens"


def _token_file(name: str, home_dir: Optional[Path] = None) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(name or ""))[:80]
    return mcp_tokens_dir(home_dir) / f"{safe}.json"


def save_oauth_tokens(name: str, tokens: dict[str, Any], home_dir: Optional[Path] = None) -> Path:
    path = _token_file(name, home_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(tokens, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def oauth_access_token(name: str, home_dir: Optional[Path] = None) -> str:
    """A stored, still-valid bearer token for this server, or ''."""
    if not name:
        return ""
    path = _token_file(name, home_dir)
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    token = str(data.get("access_token") or "").strip()
    expires_at = float(data.get("expires_at") or 0)
    if token and expires_at and time.time() > expires_at - 60:
        return ""  # expired; stage 2 refreshes it
    return token


def oauth_status(name: str, home_dir: Optional[Path] = None) -> dict[str, Any]:
    path = _token_file(name, home_dir)
    if not path.is_file():
        return {"authorized": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"authorized": False}
    return {"authorized": bool(data.get("access_token")),
            "expires_at": float(data.get("expires_at") or 0),
            "scope": str(data.get("scope") or "")}


class _McpHttpSession:
    """Streamable-HTTP MCP session: one POST per request, JSON or SSE body, session id echoed back."""

    def __init__(self, cfg: dict[str, Any], name: str = "") -> None:
        self.cfg = cfg
        self.name = str(name or "")
        self._lock = threading.RLock()
        self._session_id = ""
        self._next_id = 2
        self._initialized = False
        self._closed = False

    @property
    def is_alive(self) -> bool:
        return not self._closed

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        headers.update({str(k): str(v) for k, v in (self.cfg.get("headers") or {}).items()})
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        token = oauth_access_token(self.name)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def _payload_from_body(body: str, content_type: str) -> Optional[dict[str, Any]]:
        if "text/event-stream" not in content_type:
            try:
                parsed = json.loads(body)
            except ValueError:
                return None
            return parsed if isinstance(parsed, dict) else None
        # SSE: the reply is the last `data:` line that is a JSON-RPC message.
        found: Optional[dict[str, Any]] = None
        for line in body.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            try:
                parsed = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(parsed, dict) and ("result" in parsed or "error" in parsed):
                found = parsed
        return found

    def _post(self, payload: dict[str, Any], timeout: float) -> tuple[Optional[dict[str, Any]], str]:
        url = str(self.cfg.get("url") or "").strip()
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=self._headers(), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=max(1.0, timeout)) as resp:
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
                if sid:
                    self._session_id = sid
                body = resp.read().decode("utf-8", errors="replace")
                return self._payload_from_body(body, (resp.headers.get("Content-Type") or "").lower()), body
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            if exc.code == 401:
                raise PermissionError(
                    f"MCP server '{url}' needs authorization (401). "
                    "Set auth='oauth' for this server and authorize it from the Integrations screen."
                ) from None
            raise RuntimeError(f"MCP HTTP {exc.code} from {url}: {detail}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Cannot reach MCP server {url}: {exc.reason}") from None

    def _initialize(self, timeout: float) -> None:
        reply, _body = self._post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                       "clientInfo": {"name": "hark", "version": "3"}},
        }, timeout)
        if reply and reply.get("error"):
            raise RuntimeError(f"MCP initialize failed: {reply['error']}")
        # Notifications carry no id and answer with 202/empty.
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, timeout)
        self._initialized = True

    def request(self, method: str, params: Optional[dict[str, Any]] = None,
                timeout: float = 15.0) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise RuntimeError("MCP HTTP session is closed.")
            deadline = time.monotonic() + max(0.0, timeout)
            if not self._initialized:
                self._initialize(max(0.0, deadline - time.monotonic()))
            request_id = self._next_id
            self._next_id += 1
            reply, body = self._post({"jsonrpc": "2.0", "id": request_id,
                                      "method": method, "params": params or {}},
                                     max(0.0, deadline - time.monotonic()))
            if reply is None:
                raise RuntimeError(f"MCP server returned no JSON-RPC reply for {method}: {body[:200]}")
            if reply.get("error"):
                raise RuntimeError(f"MCP {method} failed: {reply['error']}")
            result = reply.get("result")
            return result if isinstance(result, dict) else {"result": result}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._initialized = False


class _McpStdioSession:
    """A serialized, persistent MCP stdio connection with bounded reads and cleanup."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lines: queue.Queue[Optional[str]] = queue.Queue()
        self._reader: Optional[threading.Thread] = None
        self._next_id = 2
        self._initialized = False
        self._closed = False

    @property
    def is_alive(self) -> bool:
        # An unstarted session is reusable; an explicitly closed one is not.
        return not self._closed and (self._proc is None or self._proc.poll() is None)

    def _read_stdout(self) -> None:
        proc = self._proc
        try:
            if proc is not None and proc.stdout is not None:
                for line in proc.stdout:
                    self._lines.put(line)
        finally:
            self._lines.put(None)

    def _next_message(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"MCP server '{self.cfg['command']}' did not respond before timeout.")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(f"MCP server '{self.cfg['command']}' did not respond before timeout.") from None
            if line is None:
                code = self._proc.poll() if self._proc is not None else None
                raise RuntimeError(f"MCP server exited before replying (exit code: {code}).")
            try:
                msg = json.loads(line.strip())
            except (TypeError, ValueError):
                # Ignore non-protocol stdout noise; MCP servers must keep protocol on stdout.
                continue
            if isinstance(msg, dict):
                return msg

    def _send(self, message: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise RuntimeError("MCP server process is not running.")
        proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _wait_for_id(self, request_id: int, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            msg = self._next_message(max(0.0, deadline - time.monotonic()))
            if msg.get("id") == request_id:
                if "error" in msg:
                    err = msg["error"]
                    raise RuntimeError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
                result = msg.get("result")
                return result if isinstance(result, dict) else {"result": result}

    def _resolve_command(self) -> str:
        cmd = str(self.cfg["command"])
        return shutil.which(cmd) or cmd

    def _build_env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key, raw_val in (self.cfg.get("env") or {}).items():
            k, v = str(key).strip(), str(raw_val or "")
            if not k:
                continue
            # Expand $VAR or ${VAR} from the host environment in-memory so secrets stay out of mcp.json.
            if v.startswith("${") and v.endswith("}") and len(v) > 3:
                v = os.environ.get(v[2:-1], "")
            elif v.startswith("$") and len(v) > 1 and v[1:].replace("_", "").isalnum():
                v = os.environ.get(v[1:], "")
            env[k] = v
        # Auto-hydrate GitHub MCP auth in-memory from logged-in `gh` CLI when no explicit token is set.
        args_joined = " ".join(str(a) for a in (self.cfg.get("args") or [])).lower()
        if "server-github" in args_joined and not env.get("GITHUB_PERSONAL_ACCESS_TOKEN"):
            gh_bin = shutil.which("gh")
            if gh_bin:
                try:
                    proc = subprocess.run(
                        [gh_bin, "auth", "token"],
                        capture_output=True, text=True, timeout=3.0, stdin=subprocess.DEVNULL,
                    )
                    token = (proc.stdout or "").strip()
                    if proc.returncode == 0 and token:
                        env["GITHUB_PERSONAL_ACCESS_TOKEN"] = token
                except Exception:
                    pass
        return env

    def _start(self, timeout: float) -> None:
        if self.is_alive and self._initialized:
            return
        self.close()
        argv = [self._resolve_command(), *self.cfg.get("args", [])]
        env = self._build_env()
        kwargs: dict[str, Any] = {}
        if os.name != "nt":
            kwargs["start_new_session"] = True
        else:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self._lines = queue.Queue()
        self._proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1, env=env, **kwargs,
        )
        self._closed = False
        self._reader = threading.Thread(target=self._read_stdout, name="hark-mcp-stdout", daemon=True)
        self._reader.start()
        init_id = 1
        try:
            self._send({
                "jsonrpc": "2.0", "id": init_id, "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                    "clientInfo": {"name": "hark-standalone", "version": "1.0"},
                },
            })
            self._wait_for_id(init_id, timeout)
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self._initialized = True
            self._next_id = 2
        except Exception:
            self.close()
            raise

    def request(self, method: str, params: Optional[dict[str, Any]] = None,
                timeout: float = 15.0) -> dict[str, Any]:
        with self._lock:
            deadline = time.monotonic() + max(0.0, timeout)
            try:
                self._start(max(0.0, deadline - time.monotonic()))
                request_id = self._next_id
                self._next_id += 1
                self._send({"jsonrpc": "2.0", "id": request_id,
                            "method": method, "params": params or {}})
                return self._wait_for_id(request_id, max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                self.close()
                raise
            except (BrokenPipeError, OSError):
                self.close()
                raise RuntimeError("MCP server connection was lost.") from None
            except RuntimeError:
                if not self.is_alive:
                    self.close()
                raise

    def close(self) -> None:
        """Attempt MCP shutdown, then terminate/kill within a bounded time."""
        with self._lock:
            proc = self._proc
            if proc is None:
                self._initialized = False
                self._closed = True
                return
            try:
                if proc.poll() is None and self._initialized and proc.stdin is not None:
                    shutdown_id = self._next_id
                    self._next_id += 1
                    try:
                        self._send({"jsonrpc": "2.0", "id": shutdown_id, "method": "shutdown", "params": {}})
                        self._wait_for_id(shutdown_id, 0.35)
                    except Exception:
                        pass
                    try:
                        self._send({"jsonrpc": "2.0", "method": "exit"})
                    except Exception:
                        pass
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except (OSError, ValueError):
                        pass
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    try:
                        if os.name != "nt":
                            os.killpg(proc.pid, signal.SIGTERM)
                        else:
                            proc.terminate()
                    except (OSError, ProcessLookupError):
                        pass
                    try:
                        proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        try:
                            if os.name != "nt":
                                os.killpg(proc.pid, signal.SIGKILL)
                            else:
                                proc.kill()
                        except (OSError, ProcessLookupError):
                            pass
                        try:
                            proc.wait(timeout=0.5)
                        except subprocess.TimeoutExpired:
                            pass
            finally:
                for stream in (proc.stdout, proc.stdin):
                    try:
                        if stream is not None:
                            stream.close()
                    except (OSError, ValueError):
                        pass
                self._proc = None
                self._initialized = False
                self._closed = True
                self._reader = None


_SESSIONS: dict[str, tuple[str, Any]] = {}
_SESSIONS_LOCK = threading.RLock()
_SCHEMA_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _config_signature(cfg: dict[str, Any]) -> str:
    return json.dumps([cfg.get("command"), cfg.get("args") or [], cfg.get("env") or {},
                       cfg.get("url"), cfg.get("headers") or {}, cfg.get("auth") or ""],
                      sort_keys=True, ensure_ascii=False)


def _close_session(server: str) -> None:
    with _SESSIONS_LOCK:
        entry = _SESSIONS.pop(str(server), None)
    if entry is not None:
        entry[1].close()


def shutdown_mcp_servers() -> None:
    """Close every cached local MCP process; safe to call repeatedly."""
    with _SESSIONS_LOCK:
        entries = list(_SESSIONS.values())
        _SESSIONS.clear()
    for _signature, session in entries:
        session.close()


def _session_for(server: str, cfg: dict[str, Any]) -> Any:
    key, signature = str(server), _config_signature(cfg)
    with _SESSIONS_LOCK:
        entry = _SESSIONS.get(key)
        if entry is not None and entry[0] == signature and entry[1].is_alive:
            return entry[1]
        if entry is not None:
            entry[1].close()
        session = (_McpHttpSession(cfg, key) if str(cfg.get("url") or "").strip()
                   else _McpStdioSession(cfg))
        _SESSIONS[key] = (signature, session)
        return session


def _rpc_exchange(
    cfg: dict[str, Any],
    method: str,
    params: Optional[dict[str, Any]] = None,
    timeout: float = 15.0,
    server: str = "__default__",
) -> dict[str, Any]:
    """Reuse one initialized process per server; auto-restart once on broken pipe/EOF (never on timeout)."""
    try:
        return _session_for(server, cfg).request(method, params, timeout=timeout)
    except RuntimeError as exc:
        msg = str(exc).lower()
        if "connection was lost" not in msg and "exited before replying" not in msg:
            raise
        _close_session(server)
        return _session_for(server, cfg).request(method, params, timeout=timeout)


def add_mcp_server(name: str, command: str = "", args: Optional[list[str]] = None,
                   env: Optional[dict[str, str]] = None, home_dir: Optional[Path] = None,
                   *, url: str = "", auth: str = "", headers: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Register (or replace) one server: stdio (command) or streamable HTTP (url)."""
    name = str(name or "").strip()
    command, url = str(command or "").strip(), str(url or "").strip()
    if not name:
        return {"error": "A server needs a name."}
    if not command and not url:
        return {"error": "A server needs a command (stdio) or a url (remote)."}
    if url and not url.lower().startswith(("http://", "https://")):
        return {"error": "url must start with http:// or https://."}
    if isinstance(args, str):
        args = [part for part in args.replace(",", " ").split() if part]
    servers = load_mcp_servers(home_dir)
    entry: dict[str, Any] = {"enabled": True}
    if command:
        entry.update({
            "command": command,
            "args": [str(a) for a in (args or []) if a is not None],
            "env": {str(k): str(v) for k, v in (env or {}).items()},
        })
    else:
        entry["url"] = url
        if auth:
            entry["auth"] = str(auth).strip().lower()
        if headers:
            entry["headers"] = {str(k): str(v) for k, v in headers.items()}
    servers[name] = entry
    path = save_mcp_servers(servers, home_dir)
    _close_session(name)
    return {"status": "saved", "server": name, "transport": "stdio" if command else "http",
            "servers": sorted(servers), "config": str(path)}


def remove_mcp_server(name: str, home_dir: Optional[Path] = None) -> dict[str, Any]:
    name = str(name or "").strip()
    servers = load_mcp_servers(home_dir)
    if name not in servers:
        return {"error": f"No MCP server named '{name}'. Configured: {', '.join(sorted(servers)) or '(none)'}."}
    servers.pop(name)
    path = save_mcp_servers(servers, home_dir)
    _close_session(name)
    return {"status": "removed", "server": name, "servers": sorted(servers), "config": str(path)}


def list_server_tools(server: str, home_dir: Optional[Path] = None, timeout: float = 12.0) -> dict[str, Any]:
    servers = load_mcp_servers(home_dir)
    if not server:
        return {"status": "ok", "servers": sorted(servers.keys()), "config": str(mcp_config_path(home_dir)),
                "enabled": sorted(n for n, c in servers.items() if c.get("enabled", True)),
                "items": [{"name": n, **c} for n, c in sorted(servers.items())]}
    cfg = servers.get(server)
    if not cfg:
        return {"error": f"Unknown MCP server '{server}'. Configured: {', '.join(sorted(servers)) or '(none)'}."}
    if not cfg.get("enabled", True):
        return {"error": f"MCP server '{server}' is turned off. Turn it on first."}
    try:
        res = _rpc_exchange(cfg, "tools/list", {}, timeout=timeout, server=server)
    except Exception as exc:
        return {"error": f"Could not list tools on '{server}': {exc}"}
    tools = []
    for t in (res.get("tools") or [])[:40]:
        if isinstance(t, dict) and t.get("name"):
            tname = str(t.get("name") or "")
            if isinstance(t.get("inputSchema"), dict):
                _SCHEMA_CACHE[(server, tname)] = t["inputSchema"]
            tools.append({"name": tname, "description": str(t.get("description") or "")[:160]})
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
    if not cfg.get("enabled", True):
        return {"error": f"MCP server '{server}' is turned off. Turn it on first."}
    if not tool:
        return {"error": "tool name is required."}
    try:
        res = _rpc_exchange(cfg, "tools/call", {"name": tool, "arguments": arguments or {}}, timeout=timeout, server=server)
    except Exception as exc:
        err_out: dict[str, Any] = {"error": f"MCP tool '{server}/{tool}' failed: {exc}"}
        if (server, tool) in _SCHEMA_CACHE:
            err_out["expected_schema"] = _SCHEMA_CACHE[(server, tool)]
        return err_out
    # Extract readable text from standard MCP content array.
    content = res.get("content")
    if isinstance(content, list):
        texts = [str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        combined = "\n".join(t for t in texts if t).strip()
        if combined:
            clipped = combined[:MAX_OUTPUT_CHARS] + (" …[truncated]" if len(combined) > MAX_OUTPUT_CHARS else "")
            out_dict: dict[str, Any] = {"status": "error" if res.get("isError") else "ok", "server": server, "tool": tool, "text": clipped}
            if res.get("isError"):
                schema = _SCHEMA_CACHE.get((server, tool))
                if schema is None:
                    list_server_tools(server, home_dir=home_dir, timeout=min(timeout, 6.0))
                    schema = _SCHEMA_CACHE.get((server, tool))
                if schema:
                    out_dict["expected_schema"] = schema
            return out_dict
    raw = json.dumps(res, ensure_ascii=False, default=str)
    if len(raw) > MAX_OUTPUT_CHARS:
        raw = raw[:MAX_OUTPUT_CHARS] + " …[truncated]"
    return {"status": "error" if res.get("isError") else "ok", "server": server, "tool": tool, "result": raw}


atexit.register(shutdown_mcp_servers)
