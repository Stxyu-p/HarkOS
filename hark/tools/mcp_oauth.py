"""MCP OAuth 2.1 for hark: metadata discovery, dynamic client registration, PKCE, loopback callback.

Mirrors the machine's existing convention: a public client (``token_endpoint_auth_method: none``)
with PKCE, a temporary loopback redirect such as ``http://127.0.0.1:60283/callback``, and three
files per server under ``<profile>/mcp-tokens``: the tokens, the client registration, and the
discovered authorization-server metadata.

The port is bound for the length of one authorization and then released; the registration is kept
so the next re-auth can reuse the same redirect_uri.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
from pathlib import Path
import queue
import secrets
import threading
import time
from typing import Any, Optional
from urllib.parse import parse_qs, urlencode, urlparse
import urllib.error
import urllib.request
import webbrowser

CALLBACK_PATH = "/callback"
_TIMEOUT_S = 300.0


def _tokens_dir(home_dir: Optional[Path] = None) -> Path:
    if home_dir is not None:
        base = Path(home_dir).expanduser()
    else:
        from hark.core.paths import resolve_user_paths
        base = resolve_user_paths().root
    return base / "mcp-tokens"


def _safe(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(name or ""))[:80]


def _path_for(name: str, kind: str, home_dir: Optional[Path] = None) -> Path:
    suffix = {"tokens": ".json", "client": ".client.json", "meta": ".meta.json"}[kind]
    return _tokens_dir(home_dir) / f"{_safe(name)}{suffix}"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def _get_json(url: str, timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _post_form(url: str, fields: dict[str, str], timeout: float = 20.0) -> dict[str, Any]:
    body = urlencode(fields).encode("ascii")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _post_json(url: str, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


# ── discovery ────────────────────────────────────────────────────────────────────────────────────

def discover(server_url: str, timeout: float = 10.0) -> dict[str, Any]:
    """Authorization-server metadata for an MCP endpoint.

    Order: the MCP server's own protected-resource metadata (RFC 9728), then the well-known
    authorization-server document on the same origin (RFC 8414).
    """
    parsed = urlparse(server_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("MCP server url must be http(s).")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    candidates = [
        f"{origin}/.well-known/oauth-protected-resource",
        f"{origin}/.well-known/oauth-authorization-server",
        f"{origin}/.well-known/openid-configuration",
    ]
    for url in candidates:
        try:
            data = _get_json(url, timeout=timeout)
        except (urllib.error.URLError, ValueError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("authorization_servers"):
            issuer = str(data["authorization_servers"][0]).rstrip("/")
            for meta_url in (f"{issuer}/.well-known/oauth-authorization-server",
                             f"{issuer}/.well-known/openid-configuration"):
                try:
                    meta = _get_json(meta_url, timeout=timeout)
                except (urllib.error.URLError, ValueError, OSError):
                    continue
                if isinstance(meta, dict) and meta.get("authorization_endpoint"):
                    return meta
            continue
        if data.get("authorization_endpoint") and data.get("token_endpoint"):
            return data
    raise RuntimeError(f"No OAuth metadata found for {server_url}.")


def register_client(meta: dict[str, Any], redirect_uri: str, *, name: str = "hark",
                    timeout: float = 15.0) -> dict[str, Any]:
    """Dynamic Client Registration (RFC 7591) as a public PKCE client."""
    endpoint = str(meta.get("registration_endpoint") or "").strip()
    if not endpoint:
        raise RuntimeError("This server does not offer dynamic client registration.")
    payload = {
        "client_name": name,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    data = _post_json(endpoint, payload, timeout=timeout)
    if not isinstance(data, dict) or not data.get("client_id"):
        raise RuntimeError("Client registration returned no client_id.")
    return data


# ── PKCE + loopback callback ─────────────────────────────────────────────────────────────────────

def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode("ascii").rstrip("=")
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return verifier, challenge


class _CallbackServer(http.server.HTTPServer):
    """HTTPServer that carries the queue the handler drops the callback parameters into."""

    def __init__(self, address: tuple[str, int], handler: type[http.server.BaseHTTPRequestHandler]) -> None:
        super().__init__(address, handler)
        self.callback_queue: queue.Queue = queue.Queue()


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        parsed = urlparse(self.path)
        if parsed.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        server = self.server
        if isinstance(server, _CallbackServer):
            server.callback_queue.put(params)
        body = ("<html><body style='font-family:system-ui;padding:40px'>"
                "<h2>hark: authorization received</h2><p>You can close this tab.</p></body></html>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def log_message(self, format: str, *args: Any) -> None:
        pass


def _bind(port: int = 0) -> tuple[_CallbackServer, int]:
    server = _CallbackServer(("127.0.0.1", int(port)), _CallbackHandler)
    return server, int(server.server_address[1])


def _wait_for_code(server: _CallbackServer, timeout: float, open_url: str = "") -> dict[str, str]:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        if open_url:
            # Open only once the callback is listening, so a fast browser cannot race it.
            threading.Thread(target=webbrowser.open, args=(open_url,), daemon=True).start()
        return server.callback_queue.get(timeout=timeout)
    except queue.Empty:
        raise TimeoutError("Authorization was not completed in time.") from None
    finally:
        server.shutdown()
        server.server_close()


def _redirect_for(name: str, home_dir: Optional[Path]) -> tuple[str, dict[str, Any]]:
    """Reuse the registered redirect_uri and port when possible, else pick a free one."""
    client = _read_json(_path_for(name, "client", home_dir))
    port = 0
    for uri in client.get("redirect_uris") or []:
        try:
            port = int(urlparse(str(uri)).port or 0)
        except ValueError:
            port = 0
        if port:
            break
    if port:
        try:
            server, bound = _bind(port)
        except OSError:
            server, bound = _bind(0)
    else:
        server, bound = _bind(0)
    return f"http://127.0.0.1:{bound}{CALLBACK_PATH}", {"server": server, "port": bound}


# ── the flow ────────────────────────────────────────────────────────────────────────────────────

def authorize(name: str, server_url: str, *, home_dir: Optional[Path] = None,
              open_browser: bool = True, timeout: float = _TIMEOUT_S) -> dict[str, Any]:
    """Run the whole loopback flow and store the tokens. Blocking; call it off the UI thread."""
    meta = discover(server_url)
    _write_json(_path_for(name, "meta", home_dir), meta)

    redirect_uri, bound = _redirect_for(name, home_dir)
    server = bound["server"]
    client = _read_json(_path_for(name, "client", home_dir))
    if redirect_uri not in (client.get("redirect_uris") or []):
        client = register_client(meta, redirect_uri, name=name)
        client.setdefault("redirect_uris", [redirect_uri])
        _write_json(_path_for(name, "client", home_dir), client)

    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)
    query = {
        "response_type": "code",
        "client_id": str(client.get("client_id") or ""),
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    scope = str(meta.get("scopes_supported") and " ".join(meta["scopes_supported"][:8]) or "")
    if scope:
        query["scope"] = scope
    auth_url = f"{meta['authorization_endpoint']}?{urlencode(query)}"
    params = _wait_for_code(server, timeout, auth_url if open_browser else "")
    if params.get("error"):
        raise RuntimeError(f"Authorization failed: {params['error']} {params.get('error_description') or ''}".strip())
    if params.get("state") != state:
        raise RuntimeError("Authorization state mismatch; the reply did not come from this request.")
    code = str(params.get("code") or "")
    if not code:
        raise RuntimeError("Authorization returned no code.")

    tokens = _post_form(str(meta["token_endpoint"]), {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": str(client.get("client_id") or ""),
        "code_verifier": verifier,
    })
    saved = _store_tokens(name, tokens, home_dir)
    return {"status": "authorized", "server": name, "auth_url": auth_url,
            "expires_at": saved.get("expires_at"), "scope": saved.get("scope")}


def _store_tokens(name: str, tokens: dict[str, Any], home_dir: Optional[Path]) -> dict[str, Any]:
    now = time.time()
    record = {
        "access_token": str(tokens.get("access_token") or ""),
        "token_type": str(tokens.get("token_type") or "Bearer"),
        "refresh_token": str(tokens.get("refresh_token") or ""),
        "scope": str(tokens.get("scope") or ""),
        "expires_in": int(tokens.get("expires_in") or 0),
        "expires_at": now + int(tokens.get("expires_in") or 0),
    }
    _write_json(_path_for(name, "tokens", home_dir), record)
    return record


def refresh(name: str, *, home_dir: Optional[Path] = None) -> dict[str, Any]:
    """Exchange the stored refresh token for a new access token."""
    tokens = _read_json(_path_for(name, "tokens", home_dir))
    client = _read_json(_path_for(name, "client", home_dir))
    meta = _read_json(_path_for(name, "meta", home_dir))
    refresh_token = str(tokens.get("refresh_token") or "")
    token_endpoint = str(meta.get("token_endpoint") or "")
    if not refresh_token or not token_endpoint:
        raise RuntimeError(f"No refresh token for '{name}'; authorize it again.")
    fresh = _post_form(token_endpoint, {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": str(client.get("client_id") or ""),
    })
    if not fresh.get("refresh_token"):
        fresh["refresh_token"] = refresh_token
    return _store_tokens(name, fresh, home_dir)


def access_token(name: str, *, home_dir: Optional[Path] = None, skew_s: int = 60) -> str:
    """A valid access token, refreshing it when it is about to expire."""
    tokens = _read_json(_path_for(name, "tokens", home_dir))
    token = str(tokens.get("access_token") or "")
    expires_at = float(tokens.get("expires_at") or 0)
    if token and (not expires_at or time.time() < expires_at - skew_s):
        return token
    if tokens.get("refresh_token"):
        try:
            return str(refresh(name, home_dir=home_dir).get("access_token") or "")
        except (urllib.error.URLError, ValueError, RuntimeError, OSError):
            return ""
    return ""


def status(name: str, *, home_dir: Optional[Path] = None) -> dict[str, Any]:
    tokens = _read_json(_path_for(name, "tokens", home_dir))
    client = _read_json(_path_for(name, "client", home_dir))
    return {
        "authorized": bool(tokens.get("access_token")),
        "expires_at": float(tokens.get("expires_at") or 0),
        "scope": str(tokens.get("scope") or ""),
        "client_id": str(client.get("client_id") or ""),
        "can_refresh": bool(tokens.get("refresh_token")),
    }


def revoke(name: str, *, home_dir: Optional[Path] = None) -> dict[str, Any]:
    removed = []
    for kind in ("tokens", "client", "meta"):
        path = _path_for(name, kind, home_dir)
        try:
            if path.is_file():
                os.unlink(path)
                removed.append(kind)
        except OSError:
            continue
    return {"status": "revoked", "server": name, "removed": removed}


# ── background runs for the UI ───────────────────────────────────────────────────────────────────

_STATE: dict[str, dict[str, Any]] = {}
_STATE_LOCK = threading.Lock()


def start_authorization(name: str, server_url: str, *, home_dir: Optional[Path] = None) -> dict[str, Any]:
    """Kick the flow off in a thread; the screen polls ``authorization_status``."""
    key = str(name or "").strip()
    if not key:
        return {"error": "A server name is required."}
    with _STATE_LOCK:
        running = _STATE.get(key)
        if running and running.get("state") == "authorizing":
            return {"status": "authorizing", "server": key, "auth_url": running.get("auth_url", "")}
        _STATE[key] = {"state": "authorizing", "auth_url": "", "error": ""}

    def _run() -> None:
        try:
            result = authorize(key, server_url, home_dir=home_dir)
            with _STATE_LOCK:
                _STATE[key] = {"state": "authorized", "auth_url": result.get("auth_url", ""), "error": ""}
        except Exception as exc:  # the screen shows whatever went wrong
            with _STATE_LOCK:
                _STATE[key] = {"state": "failed", "auth_url": "", "error": f"{type(exc).__name__}: {exc}"}

    threading.Thread(target=_run, daemon=True, name=f"mcp-oauth-{key}").start()
    return {"status": "authorizing", "server": key}


def authorization_status(name: str, *, home_dir: Optional[Path] = None) -> dict[str, Any]:
    key = str(name or "").strip()
    with _STATE_LOCK:
        run = dict(_STATE.get(key) or {})
    return {"server": key, **(run or {"state": "idle"}), **status(key, home_dir=home_dir)}

