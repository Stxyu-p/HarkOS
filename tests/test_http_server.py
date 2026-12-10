"""Live-server integration tests for the stdlib HTTP adapter (Task 3).

Every test here talks HTTP to a **real** ``ThreadingHTTPServer`` bound to
port 0 on loopback, driven by ``http.client`` — no TestClient, no fakes of
the wire. Fixtures shut the server down in ``finally`` (daemon threads),
so a failure can never leak a listening socket into the next test.

Coverage (brief Step 1 a–e + controller additions):
(a) ``GET /`` -> 200 + ``Set-Cookie: hark_ui_session`` (HttpOnly/Strict),
(b) write without a UI session -> 403 with the exact legacy detail;
    forged ``Origin`` -> 403 "Cross-origin writes are forbidden.",
(c) ``GET /js/../hark_api.py`` -> 404 (traversal guard stays verbatim),
(d) ``GET /app.js`` with ``Accept-Encoding: gzip`` -> gzip body that
    decompresses back to the plain body,
(e) ETag -> ``If-None-Match`` -> 304 empty + ETag + ``Cache-Control: no-cache``,
(f) HEAD/OPTIONS pass loopback without a session,
(g) 404 ``{"detail": "Not Found"}`` body shape,
(h) auth runs pre-dispatch for every method incl. 404/405/static fallthrough,
(i) ``enforce_write_boundary`` unit branches: remote+bearer, loopback-bound
    "this device only", remote OPTIONS pass-through,
(j) Task 1 minors: ``Headers`` mutation + immutable-URL scheme wrap.
"""

from __future__ import annotations

import gzip
import hashlib
import http.client
import importlib.util
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hark.http import Headers, Request, Response, Router  # noqa: E402

DETAIL_DEVICE_ONLY = "This HARK server accepts requests from this device only."
DETAIL_BEARER = "A valid bearer token is required for remote access."
DETAIL_CROSS_ORIGIN = "Cross-origin writes are forbidden."
DETAIL_UI_SESSION = "A verified HARK UI session is required."


# --------------------------------------------------------------------------
# Module loading for hark_serve (same spec pattern the other serve tests use)
# --------------------------------------------------------------------------


def _load_serve(name: str):
    path = ROOT / "hark_serve.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeProgressBus:
    def __init__(self):
        self.events: list[tuple] = []

    def emit(self, kind, step, detail, meta=None):
        self.events.append((kind, step, detail, meta))


class _FakeCore:
    """Minimal core surface: UI_SESSIONS + PROGRESS_BUS (the bits Task 3 uses)."""

    def __init__(self):
        from hark.core.approvals import UISessionRegistry

        self.UI_SESSIONS = UISessionRegistry()
        self.PROGRESS_BUS = _FakeProgressBus()


# --------------------------------------------------------------------------
# Live-server fixture: real ThreadingHTTPServer on port 0, daemon thread
# --------------------------------------------------------------------------


def _start_server(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _request(port: int, method: str, path: str, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        set_cookies = [v for k, v in resp.getheaders() if k.lower() == "set-cookie"]
        return resp.status, hdrs, set_cookies, data
    finally:
        conn.close()


@pytest.fixture()
def serve_and_core():
    serve = _load_serve("hark_serve_stdlib_test")
    core = _FakeCore()
    commands = serve._HOTKEY_MOD.CommandBus()
    return serve, core, commands


@pytest.fixture()
def live(serve_and_core):
    serve, core, commands = serve_and_core
    router = serve.create_static_router(core, commands=commands)
    handler_cls = serve.make_stdlib_handler([router], host="127.0.0.1", auth_token="", core=core)
    server, thread = _start_server(handler_cls)
    try:
        yield server.server_address[1], core, commands, serve
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _get_session(port: int):
    """GET / and return (session_id, ui_token, raw Set-Cookie header)."""
    status, _hdrs, set_cookies, body = _request(port, "GET", "/")
    assert status == 200
    assert len(set_cookies) == 1
    cookie = set_cookies[0]
    session_id = cookie.split(";", 1)[0].split("=", 1)[1].strip().strip('"')
    html = body.decode("utf-8")
    marker = '<meta name="hark-ui-token" content="'
    start = html.index(marker) + len(marker)
    ui_token = html[start:html.index('"', start)]
    return session_id, ui_token, cookie


# --------------------------------------------------------------------------
# (a) GET / serves the console + sets the UI session cookie
# --------------------------------------------------------------------------


def test_index_200_sets_httponly_strict_session_cookie(live):
    port, core, _commands, _serve = live
    status, hdrs, set_cookies, body = _request(port, "GET", "/")
    assert status == 200
    assert hdrs.get("cache-control") == "no-store, no-cache, must-revalidate, private"
    assert hdrs.get("pragma") == "no-cache"
    assert len(set_cookies) == 1
    cookie = set_cookies[0]
    assert cookie.startswith("hark_ui_session=")
    lowered = cookie.lower()
    assert "httponly" in lowered
    assert "samesite=strict" in lowered
    assert "max-age=2592000" in lowered  # 30 days
    assert "secure" not in lowered  # plain http on loopback: no Secure attr
    html = body.decode("utf-8")
    assert '<meta name="hark-ui-token" content="' in html
    # The issued cookie/token pair must verify (end-to-end auth proof).
    session_id, ui_token, _ = _get_session(port)
    assert core.UI_SESSIONS.verify(session_id, ui_token)


# --------------------------------------------------------------------------
# Static routes: verbatim harness (overlay/css/js/engine/favicon)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path,media_contains",
    [
        ("/overlay", "text/html"),
        ("/app.css", "text/css"),
        ("/app.js", "application/javascript"),
        ("/engine.js", "application/javascript"),
        ("/style.css", "text/css"),
        ("/favicon.svg", "image/svg+xml"),
    ],
)
def test_static_routes_200_with_no_cache_and_etag(live, path, media_contains):
    port, _core, _commands, _serve = live
    status, hdrs, _cookies, body = _request(port, "GET", path)
    assert status == 200, path
    assert media_contains in hdrs.get("content-type", "")
    assert hdrs.get("cache-control") == "no-cache"
    expected = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
    assert hdrs.get("etag") == expected
    assert hdrs.get("content-length") == str(len(body))
    assert body  # every static asset is non-empty on disk


# --------------------------------------------------------------------------
# (e) ETag round-trip -> 304 (empty body, ETag + no-cache preserved)
# --------------------------------------------------------------------------


def test_etag_if_none_match_returns_304(live):
    port, *_ = live
    status, hdrs, _c, body = _request(port, "GET", "/app.js")
    assert status == 200
    etag = hdrs["etag"]
    status2, hdrs2, _c2, body2 = _request(
        port, "GET", "/app.js", headers={"If-None-Match": etag}
    )
    assert status2 == 304
    assert body2 == b""
    assert hdrs2.get("etag") == etag
    assert hdrs2.get("cache-control") == "no-cache"
    assert hdrs2.get("content-length") == "0"


def test_etag_mismatch_returns_200_with_body(live):
    port, *_ = live
    status, _h, _c, body = _request(
        port, "GET", "/app.js", headers={"If-None-Match": '"stale-etag"'}
    )
    assert status == 200
    assert body


# --------------------------------------------------------------------------
# (c) JS traversal guard stays verbatim -> 404
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/js/../hark_api.py",
        "/js/%2e%2e/hark_api.py",
        "/js/%5chark_api.py",
        "/js/does-not-exist.js",
        "/js/api.js%00.png",
    ],
)
def test_js_traversal_is_404(live, path):
    port, *_ = live
    status, _h, _c, body = _request(port, "GET", path)
    assert status == 404, path
    assert json.loads(body) == {"detail": "JS asset not found"}


def test_js_module_served_from_subtree(live):
    port, *_ = live
    status, hdrs, _c, body = _request(port, "GET", "/js/api.js")
    assert status == 200
    assert "application/javascript" in hdrs.get("content-type", "")
    # The asset pipeline reads text (universal newlines); compare on text.
    expected = (ROOT / "src" / "standalone" / "js" / "api.js").read_text(encoding="utf-8")
    assert body.decode("utf-8") == expected


# --------------------------------------------------------------------------
# (d) gzip: Accept-Encoding gzip + body >= 1024 -> Content-Encoding: gzip
# (/app.js is only ~300 bytes, below the GZipMiddleware floor — /engine.js
# at ~126 KB is the honest round-trip subject; /app.js covers ETag below.)
# --------------------------------------------------------------------------


def test_engine_js_gzip_roundtrip(live):
    port, *_ = live
    plain_status, plain_hdrs, _c, plain = _request(port, "GET", "/engine.js")
    assert plain_status == 200
    assert len(plain) >= 1024
    assert "content-encoding" not in plain_hdrs
    status, hdrs, _c2, gzipped = _request(
        port, "GET", "/engine.js", headers={"Accept-Encoding": "gzip"}
    )
    assert status == 200
    assert hdrs.get("content-encoding") == "gzip"
    assert int(hdrs["content-length"]) == len(gzipped)
    assert len(gzipped) < len(plain)
    assert gzip.decompress(gzipped) == plain


def test_small_body_is_not_gzipped(live):
    port, *_ = live
    # favicon.svg is far below the 1024-byte GZipMiddleware floor.
    status, hdrs, _c, body = _request(
        port, "GET", "/favicon.svg", headers={"Accept-Encoding": "gzip"}
    )
    assert status == 200
    assert len(body) < 1024
    assert "content-encoding" not in hdrs


def test_non_gzip_accept_encoding_is_not_gzipped(live):
    port, *_ = live
    status, hdrs, _c, _body = _request(
        port, "GET", "/engine.js", headers={"Accept-Encoding": "deflate, br"}
    )
    assert status == 200
    assert "content-encoding" not in hdrs


# --------------------------------------------------------------------------
# (b)/(h) Auth: write boundary pre-dispatch, every method, every path kind
# --------------------------------------------------------------------------


def test_post_without_ui_session_is_403_exact_detail(live):
    port, *_ = live
    payload = json.dumps({"action": "toggle_call"}).encode("utf-8")
    status, _h, _c, body = _request(
        port, "POST", "/api/plugins/hark/commands", body=payload,
        headers={"Content-Type": "application/json"},
    )
    assert status == 403
    assert json.loads(body) == {"detail": DETAIL_UI_SESSION}


def test_post_with_forged_origin_is_403_before_session_check(live):
    port, core, _commands, _serve = live
    session_id, ui_token, _cookie = _get_session(port)
    payload = json.dumps({"action": "toggle_call"}).encode("utf-8")
    status, _h, _c, body = _request(
        port, "POST", "/api/plugins/hark/commands", body=payload,
        headers={
            "Content-Type": "application/json",
            "Origin": "https://evil.example.com",
            "Cookie": f"hark_ui_session={session_id}",
            "X-Hark-UI-Token": ui_token,
        },
    )
    assert status == 403
    assert json.loads(body) == {"detail": DETAIL_CROSS_ORIGIN}
    assert core.PROGRESS_BUS.events == []  # handler never ran


def test_post_to_unknown_path_still_requires_session(live):
    # Review Focus #4: the 404 fallthrough must not skip the auth gate.
    port, *_ = live
    status, _h, _c, body = _request(port, "POST", "/definitely/not/a/route", body=b"{}")
    assert status == 403
    assert json.loads(body) == {"detail": DETAIL_UI_SESSION}


def test_post_to_static_route_still_requires_session(live):
    port, *_ = live
    status, _h, _c, body = _request(port, "POST", "/app.js", body=b"{}")
    assert status == 403
    assert json.loads(body) == {"detail": DETAIL_UI_SESSION}


def test_write_with_valid_session_reaches_route(live):
    port, core, commands, _serve = live
    session_id, ui_token, _cookie = _get_session(port)
    payload = json.dumps({"action": "toggle_call"}).encode("utf-8")
    status, _h, _c, body = _request(
        port, "POST", "/api/plugins/hark/commands", body=payload,
        headers={
            "Content-Type": "application/json",
            "Cookie": f"hark_ui_session={session_id}",
            "X-Hark-UI-Token": ui_token,
        },
    )
    assert status == 200
    data = json.loads(body)
    assert data["ok"] is True
    assert data["command"]["action"] == "toggle_call"
    assert data["command"]["source"] == "api"
    # Same bus side effects as the FastAPI handler: poll sees it, PROGRESS_BUS emitted.
    seq, items = commands.poll(0)
    assert seq == data["command"]["seq"]
    assert [i["action"] for i in items] == ["toggle_call"]
    assert len(core.PROGRESS_BUS.events) == 1
    kind, step, detail, meta = core.PROGRESS_BUS.events[0]
    assert (kind, step, detail) == ("command", "toggle_call", "api")
    assert meta["action"] == "toggle_call"


def test_get_commands_poll(live):
    port, _core, commands, _serve = live
    item = commands.push("toggle_mute", source="api")
    status, _h, _c, body = _request(port, "GET", "/api/plugins/hark/commands?since=0")
    assert status == 200
    data = json.loads(body)
    assert data["ok"] is True
    assert data["seq"] == item["seq"]
    assert [c["action"] for c in data["commands"]] == ["toggle_mute"]
    status2, _h2, _c2, body2 = _request(
        port, "GET", f"/api/plugins/hark/commands?since={item['seq']}"
    )
    assert json.loads(body2)["commands"] == []


def test_post_command_unknown_action_is_400_with_bus_detail(live):
    port, core, _commands, _serve = live
    session_id, ui_token, _cookie = _get_session(port)
    payload = json.dumps({"action": "dance_for_me"}).encode("utf-8")
    status, _h, _c, body = _request(
        port, "POST", "/api/plugins/hark/commands", body=payload,
        headers={
            "Content-Type": "application/json",
            "Cookie": f"hark_ui_session={session_id}",
            "X-Hark-UI-Token": ui_token,
        },
    )
    assert status == 400
    assert "dance_for_me" in json.loads(body)["detail"]
    assert core.PROGRESS_BUS.events == []


def test_loopback_origin_writes_allowed_with_session(live):
    port, *_ = live
    session_id, ui_token, _cookie = _get_session(port)
    for origin in ("http://localhost:7865", "http://127.0.0.1:7865", "http://[::1]:7865"):
        payload = json.dumps({"action": "toggle_call"}).encode("utf-8")
        status, _h, _c, _body = _request(
            port, "POST", "/api/plugins/hark/commands", body=payload,
            headers={
                "Content-Type": "application/json",
                "Origin": origin,
                "Cookie": f"hark_ui_session={session_id}",
                "X-Hark-UI-Token": ui_token,
            },
        )
        assert status == 200, origin


def test_chunked_request_is_411_and_never_dispatched(live):
    """``Transfer-Encoding: chunked`` -> 411 (the adapter never de-chunks).

    Raw socket: http.client only sends chunked with explicit header tricks;
    a hand-rolled request line is the honest way to prove the 411 path.
    The route must never run — the body is not consumed as a write.
    """
    import socket

    port, _core, commands, _serve = live
    before, _ = commands.poll(0)
    payload = b'{"action":"toggle_call"}'
    chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(payload), payload)
    request = (
        b"POST /api/plugins/hark/commands HTTP/1.1\r\n"
        b"Host: 127.0.0.1\r\n"
        b"Content-Type: application/json\r\n"
        b"Transfer-Encoding: chunked\r\n"
        b"Connection: close\r\n"
        b"\r\n" + chunked
    )
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(request)
        raw = b""
        while True:
            data = sock.recv(4096)
            if not data:
                break
            raw += data
    text = raw.decode("utf-8", "replace")
    assert text.startswith("HTTP/1.1 411"), text[:200]
    assert "Chunked request bodies are not supported" in text
    after, _ = commands.poll(0)
    assert after == before  # nothing was dispatched onto the bus


# --------------------------------------------------------------------------
# (e) HEAD / OPTIONS pass the loopback gate without a UI session
# --------------------------------------------------------------------------


def test_head_and_options_pass_loopback_without_session(live):
    port, *_ = live
    status, hdrs, _c, body = _request(port, "HEAD", "/app.js")
    assert status == 200
    assert body == b""  # HEAD never carries a body on the wire
    assert hdrs.get("etag")
    # Content-Length advertises the GET size even though no body is sent.
    _s, get_hdrs, _c2, get_body = _request(port, "GET", "/app.js")
    assert hdrs.get("content-length") == str(len(get_body))

    status, _h, _c, _b = _request(port, "OPTIONS", "/app.js")
    assert status == 405  # passes auth, then the router 405s (no OPTIONS route)


def test_head_on_unknown_path_is_404_without_body(live):
    port, *_ = live
    status, _h, _c, body = _request(port, "HEAD", "/no-such-page")
    assert status == 404
    assert body == b""


# --------------------------------------------------------------------------
# (g) 404 / 405 body shape
# --------------------------------------------------------------------------


def test_unknown_get_path_404_detail_shape(live):
    port, *_ = live
    status, _h, _c, body = _request(port, "GET", "/definitely/not/here")
    assert status == 404
    assert json.loads(body) == {"detail": "Not Found"}


def test_wrong_method_on_known_path_is_405_with_allow(live):
    port, *_ = live
    session_id, ui_token, _cookie = _get_session(port)
    status, hdrs, _c, body = _request(
        port, "DELETE", "/app.js",
        headers={
            "Cookie": f"hark_ui_session={session_id}",
            "X-Hark-UI-Token": ui_token,
        },
    )
    assert status == 405
    assert json.loads(body) == {"detail": "Method Not Allowed"}
    assert "GET" in hdrs.get("allow", "")


# --------------------------------------------------------------------------
# Dummy non-API write route: proves the gate is path-agnostic (not /api-only)
# --------------------------------------------------------------------------


def test_dummy_post_route_auth_gate(serve_and_core):
    serve, core, commands = serve_and_core
    router = serve.create_static_router(core, commands=commands)

    @router.post("/dummy-write")
    async def dummy_write(body: dict):
        return {"echo": body}

    handler_cls = serve.make_stdlib_handler([router], host="127.0.0.1", auth_token="", core=core)
    server, thread = _start_server(handler_cls)
    try:
        port = server.server_address[1]
        # No session -> 403.
        status, _h, _c, body = _request(port, "POST", "/dummy-write", body=b'{"x": 1}')
        assert status == 403
        assert json.loads(body) == {"detail": DETAIL_UI_SESSION}
        # Forged Origin (even with a valid session) -> 403 cross-origin.
        session_id, ui_token, _cookie = _get_session(port)
        status, _h, _c, body = _request(
            port, "POST", "/dummy-write", body=b'{"x": 1}',
            headers={
                "Origin": "https://evil.example.com",
                "Cookie": f"hark_ui_session={session_id}",
                "X-Hark-UI-Token": ui_token,
            },
        )
        assert status == 403
        assert json.loads(body) == {"detail": DETAIL_CROSS_ORIGIN}
        # Valid session, no Origin -> reaches the handler.
        status, _h, _c, body = _request(
            port, "POST", "/dummy-write", body=b'{"x": 1}',
            headers={
                "Cookie": f"hark_ui_session={session_id}",
                "X-Hark-UI-Token": ui_token,
            },
        )
        assert status == 200
        assert json.loads(body) == {"echo": {"x": 1}}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# --------------------------------------------------------------------------
# (i) enforce_write_boundary unit branches (remote paths need no real socket)
# --------------------------------------------------------------------------


def _verify_always(_sid, _tok):
    return True


def _verify_never(_sid, _tok):
    return False


def test_enforce_remote_client_on_loopback_bind_is_device_only(serve_and_core):
    serve, _core, _commands = serve_and_core
    result = serve.enforce_write_boundary(
        "POST", "203.0.113.9", {}, {}, host_loopback=True,
        bearer_token="", verify_fn=_verify_always,
    )
    assert result == (403, DETAIL_DEVICE_ONLY)


def test_enforce_remote_get_on_loopback_bind_is_also_device_only(serve_and_core):
    # Middleware parity: the device-only rejection applies to reads too.
    serve, _core, _commands = serve_and_core
    result = serve.enforce_write_boundary(
        "GET", "198.51.100.4", {}, {}, host_loopback=True,
        bearer_token="", verify_fn=_verify_never,
    )
    assert result == (403, DETAIL_DEVICE_ONLY)


def test_enforce_remote_requires_bearer_when_bound_remote(serve_and_core):
    serve, _core, _commands = serve_and_core
    token = "t" * 32
    # No Authorization -> 401.
    assert serve.enforce_write_boundary(
        "POST", "203.0.113.9", {}, {}, host_loopback=False,
        bearer_token=token, verify_fn=_verify_never,
    ) == (401, DETAIL_BEARER)
    # Wrong token -> 401.
    assert serve.enforce_write_boundary(
        "POST", "203.0.113.9", {"Authorization": "Bearer wrong"}, {},
        host_loopback=False, bearer_token=token, verify_fn=_verify_never,
    ) == (401, DETAIL_BEARER)
    # Correct token -> allowed (None), regardless of UI session.
    assert serve.enforce_write_boundary(
        "POST", "203.0.113.9", {"Authorization": f"Bearer {token}"}, {},
        host_loopback=False, bearer_token=token, verify_fn=_verify_never,
    ) is None
    # Remote GET with the token is allowed too (middleware parity).
    assert serve.enforce_write_boundary(
        "GET", "203.0.113.9", {"Authorization": f"Bearer {token}"}, {},
        host_loopback=False, bearer_token=token, verify_fn=_verify_never,
    ) is None


def test_enforce_remote_options_passes_without_bearer(serve_and_core):
    serve, _core, _commands = serve_and_core
    assert serve.enforce_write_boundary(
        "OPTIONS", "203.0.113.9", {}, {}, host_loopback=False,
        bearer_token="", verify_fn=_verify_never,
    ) is None


def test_enforce_loopback_reads_pass_writes_need_session(serve_and_core):
    serve, _core, _commands = serve_and_core
    for method in ("GET", "HEAD", "OPTIONS"):
        assert serve.enforce_write_boundary(
            method, "127.0.0.1", {}, {}, host_loopback=True,
            bearer_token="", verify_fn=_verify_never,
        ) is None, method
    # Write, no (valid) session -> 403 UI session detail.
    assert serve.enforce_write_boundary(
        "DELETE", "127.0.0.1", {}, {}, host_loopback=True,
        bearer_token="", verify_fn=_verify_never,
    ) == (403, DETAIL_UI_SESSION)
    # Write with a verified session -> allowed.
    assert serve.enforce_write_boundary(
        "DELETE", "127.0.0.1",
        {"X-Hark-UI-Token": "tok"}, {"hark_ui_session": "sid"},
        host_loopback=True, bearer_token="", verify_fn=_verify_always,
    ) is None


def test_enforce_loopback_ipv6_and_mapped_loopback(serve_and_core):
    serve, _core, _commands = serve_and_core
    for host in ("::1", "::ffff:127.0.0.1"):
        assert serve.enforce_write_boundary(
            "GET", host, {}, {}, host_loopback=True,
            bearer_token="", verify_fn=_verify_never,
        ) is None, host


def test_enforce_cross_origin_write_blocked_even_with_session(serve_and_core):
    serve, _core, _commands = serve_and_core
    assert serve.enforce_write_boundary(
        "PUT", "127.0.0.1",
        {"Origin": "https://evil.example.com", "X-Hark-UI-Token": "tok"},
        {"hark_ui_session": "sid"},
        host_loopback=True, bearer_token="", verify_fn=_verify_always,
    ) == (403, DETAIL_CROSS_ORIGIN)


def test_validate_bind_rejects_non_loopback_without_long_token(serve_and_core, monkeypatch):
    serve, _core, _commands = serve_and_core
    monkeypatch.delenv("HARK_AUTH_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="at least 24 characters"):
        serve.validate_bind("0.0.0.0", "")
    with pytest.raises(RuntimeError):
        serve.validate_bind("0.0.0.0", "short")
    # Loopback binds never need a token; a long token always passes.
    assert serve.validate_bind("127.0.0.1", "") == ("127.0.0.1", True, "")
    assert serve.validate_bind("localhost", "") == ("localhost", True, "")
    assert serve.validate_bind("0.0.0.0", "t" * 24)[1] is False


def test_make_stdlib_handler_rejects_non_loopback_without_token(serve_and_core):
    serve, core, commands = serve_and_core
    router = serve.create_static_router(core, commands=commands)
    with pytest.raises(RuntimeError, match="at least 24 characters"):
        serve.make_stdlib_handler([router], host="0.0.0.0", auth_token="", core=core)


def test_make_handler_requires_injected_gate_and_loopback_fact(serve_and_core):
    # The adapter holds NO auth logic of its own (review Critical, fix
    # round 1): enforce_fn and host_loopback are required kwargs — omitting
    # either is a TypeError, never a silent fail-open default.
    from hark.http.server import make_handler

    serve, core, commands = serve_and_core
    router = serve.create_static_router(core, commands=commands)
    with pytest.raises(TypeError):
        make_handler([router], host="127.0.0.1", auth_token="", core=core)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        make_handler(  # type: ignore[call-arg]
            [router], host="127.0.0.1", auth_token="", core=core,
            enforce_fn=serve.enforce_write_boundary,
        )
    # Fully wired (same kwargs make_stdlib_handler passes) builds fine.
    handler_cls = make_handler(
        [router], host="127.0.0.1", auth_token="", core=core,
        enforce_fn=serve.enforce_write_boundary, host_loopback=True,
    )
    assert handler_cls is not None


# --------------------------------------------------------------------------
# (j) Task 1 minors: Headers mutation + immutable URL scheme override
# --------------------------------------------------------------------------


def test_headers_set_replaces_first_and_drops_duplicates():
    h = Headers([("X-One", "1"), ("x-one", "2"), ("Other", "o")])
    h.set("X-ONE", "9")
    assert h.get("x-one") == "9"
    assert [v for k, v in h.items() if k.lower() == "x-one"] == ["9"]
    assert h.get("other") == "o"


def test_headers_append_adds_without_replacing():
    h = Headers([("Set-Cookie", "a=1")])
    h.append("Set-Cookie", "b=2")
    assert h.get("set-cookie") == "a=1"  # first occurrence still wins on read
    assert [v for k, v in h.items()] == ["a=1", "b=2"]
    h.set("Set-Cookie", "c=3")
    assert h.items() == [("Set-Cookie", "c=3")]


def test_headers_set_on_missing_key_adds():
    h = Headers()
    h.set("Content-Length", "42")
    assert h.get("content-length") == "42"


def test_response_headers_mutable_after_construction():
    resp = Response(body=b"hi")
    resp.headers.set("Content-Length", "2")
    resp.headers.append("Set-Cookie", "a=1")
    resp.headers.append("Set-Cookie", "b=2")
    assert resp.headers.get("content-length") == "2"
    assert [v for k, v in resp.headers.items() if k.lower() == "set-cookie"] == ["a=1", "b=2"]


def test_request_explicit_scheme_wraps_immutable_url_object():
    from urllib.parse import urlsplit

    url = urlsplit("https://127.0.0.1:7865/x")
    # ParseResult is immutable: scheme= must still win via a _URL wrapper.
    req = Request(path="/x", url=url, scheme="http")
    assert req.url.scheme == "http"
    req2 = Request(path="/x", url=url)
    assert req2.url.scheme == "https"  # untouched when no override given


def test_request_explicit_scheme_wins_on_mutable_url_object():
    class FakeURL:
        scheme = "https"

    req = Request(path="/x", url=FakeURL(), scheme="http")
    assert req.url.scheme == "http"


# --------------------------------------------------------------------------
# (k) Task 4: stdlib streaming — SSE async gen + ZIP bytes over the wire
# --------------------------------------------------------------------------

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _streaming_router():
    """Router whose handlers return ``stream_response(...)`` markers."""
    from hark.http import HttpError, stream_response

    router = Router()

    @router.get("/stream-test")
    async def stream_test():
        async def gen():
            for i in range(3):
                yield f"event: progress\ndata: frame-{i}\n\n"

        return stream_response(gen(), "text/event-stream", dict(SSE_HEADERS))

    @router.get("/sync-stream-test")
    async def sync_stream_test():
        def gen():
            yield "event: progress\ndata: sync-0\n\n"
            yield b"event: progress\ndata: sync-1\n\n"

        return stream_response(gen(), "text/event-stream", dict(SSE_HEADERS))

    @router.get("/zip-test")
    async def zip_test():
        import io

        return stream_response(
            io.BytesIO(b"PK-fake-zip-payload"),
            "application/zip",
            {"Content-Disposition": "attachment; filename=hark-activity-export.zip"},
        )

    @router.get("/bytes-test")
    async def bytes_test():
        return stream_response(b"raw-bytes-body", "application/octet-stream")

    @router.get("/pre-yield-error")
    async def pre_yield_error():
        async def gen():
            raise HttpError(503, "stream unavailable")
            yield ""  # pragma: no cover - unreachable, makes this an async gen

        return stream_response(gen(), "text/event-stream", dict(SSE_HEADERS))

    @router.get("/post-yield-error")
    async def post_yield_error():
        async def gen():
            yield "event: progress\ndata: before-error\n\n"
            raise HttpError(503, "boom after yield")

        return stream_response(gen(), "text/event-stream", dict(SSE_HEADERS))

    return router


@pytest.fixture()
def live_stream(serve_and_core):
    serve, core, commands = serve_and_core
    router = _streaming_router()
    handler_cls = serve.make_stdlib_handler([router], host="127.0.0.1", auth_token="", core=core)
    server, thread = _start_server(handler_cls)
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_async_gen_stream_three_frames_and_headers(live_stream):
    port = live_stream
    status, hdrs, _cookies, body = _request(port, "GET", "/stream-test")
    assert status == 200
    assert hdrs.get("content-type") == "text/event-stream"
    assert hdrs.get("cache-control") == "no-cache"
    assert hdrs.get("connection") == "keep-alive"
    assert hdrs.get("x-accel-buffering") == "no"
    # Chunked framing, never a buffered Content-Length.
    assert "content-length" not in hdrs
    assert "chunked" in hdrs.get("transfer-encoding", "")
    text = body.decode("utf-8")
    for i in range(3):
        assert f"data: frame-{i}" in text


def test_sync_iterator_stream_mixed_str_bytes(live_stream):
    port = live_stream
    status, hdrs, _cookies, body = _request(port, "GET", "/sync-stream-test")
    assert status == 200
    assert hdrs.get("content-type") == "text/event-stream"
    text = body.decode("utf-8")
    assert "data: sync-0" in text
    assert "data: sync-1" in text


def test_zip_bytes_stream_complete_with_content_disposition(live_stream):
    port = live_stream
    status, hdrs, _cookies, body = _request(port, "GET", "/zip-test")
    assert status == 200
    assert hdrs.get("content-type") == "application/zip"
    assert hdrs.get("content-disposition") == "attachment; filename=hark-activity-export.zip"
    assert body == b"PK-fake-zip-payload"


def test_plain_bytes_stream_body(live_stream):
    port = live_stream
    status, hdrs, _cookies, body = _request(port, "GET", "/bytes-test")
    assert status == 200
    assert hdrs.get("content-type") == "application/octet-stream"
    assert body == b"raw-bytes-body"


def test_pre_yield_http_error_returns_its_status_not_200(live_stream):
    port = live_stream
    status, _hdrs, _cookies, body = _request(port, "GET", "/pre-yield-error")
    assert status == 503
    assert json.loads(body) == {"detail": "stream unavailable"}


def test_post_yield_http_error_ends_stream_silently(live_stream, caplog):
    import logging

    port = live_stream
    with caplog.at_level(logging.WARNING):
        status, _hdrs, _cookies, body = _request(port, "GET", "/post-yield-error")
    # Status already committed (200); the first frame arrived intact and
    # the stream then ended — no second status, no 500.
    assert status == 200
    assert b"data: before-error" in body
    assert "stream unavailable" not in body.decode("utf-8", "replace")
    warning_text = "\n".join(
        record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING
    )
    assert "post-yield" in warning_text or "boom after yield" in warning_text


def test_disconnect_mid_stream_ends_handler_without_traceback(serve_and_core, caplog):
    import asyncio
    import logging
    import socket

    serve, core, _commands = serve_and_core
    started = threading.Event()
    finished = threading.Event()

    router = Router()
    from hark.http import stream_response

    @router.get("/never-ending")
    async def never_ending():
        async def gen():
            started.set()
            try:
                while True:
                    yield "event: progress\ndata: tick\n\n"
                    await asyncio.sleep(0.05)
            finally:
                finished.set()

        return stream_response(gen(), "text/event-stream", dict(SSE_HEADERS))

    handler_cls = serve.make_stdlib_handler([router], host="127.0.0.1", auth_token="", core=core)
    server, thread = _start_server(handler_cls)
    try:
        port = server.server_address[1]
        with caplog.at_level(logging.DEBUG):
            sock = socket.create_connection(("127.0.0.1", port), timeout=5)
            sock.sendall(b"GET /never-ending HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            assert started.wait(timeout=5)
            # Read until the first tick frame arrives (headers arrive in
            # their own segment first), then slam the socket shut.
            data = b""
            while b"data: tick" not in data:
                chunk = sock.recv(65536)
                assert chunk, "server closed the stream early"
                data += chunk
            sock.close()
            assert finished.wait(timeout=5), "handler thread kept streaming after disconnect"
        error_records = [
            record
            for record in caplog.records
            if record.levelno >= logging.ERROR and record.exc_info is not None
        ]
        assert error_records == [], [r.getMessage() for r in error_records]
        assert "Traceback" not in caplog.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_stream_response_marker_carries_gen_media_type_headers():
    from hark.http import StreamResponse, stream_response

    def gen():
        yield b"x"

    marker = stream_response(gen(), "application/zip", {"Content-Disposition": "attachment"})
    assert isinstance(marker, StreamResponse)
    assert marker.media_type == "application/zip"
    assert marker.headers.get("content-disposition") == "attachment"


def test_is_disconnected_is_async_and_false_on_stdlib_request():
    import asyncio
    import inspect

    assert inspect.iscoroutinefunction(Request.is_disconnected)
    assert asyncio.run(Request().is_disconnected()) is False


# --------------------------------------------------------------------------
# Task 7 flip: main() defaults to the stdlib backend (R-T7-3)
#
# These spawn the real entry point (``python hark_serve.py --no-hotkey``)
# in a subprocess and talk HTTP over a socket, because only the wire can
# prove which backend ``main()`` selected. Backend identity pin:
# the stdlib handler sets ``server_version = "hark-stdlib/1.0"``
# (hark/http/server.py:155, emitted by BaseHTTPRequestHandler.send_response
# as ``Server: hark-stdlib/1.0 ...``), while uvicorn emits ``Server:
# uvicorn``. At BASE 28993c9 the default is FastAPI/uvicorn, so the
# default-backend test below FAILS pre-flip on the Server header even
# though every route already answers -- that is the RED.
# --------------------------------------------------------------------------

import os as _os
import socket as _socket
import subprocess as _subprocess
import time as _time


def _free_port() -> int:
    with _socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _spawn_main(backend_env, tmp_path):
    """Spawn ``python hark_serve.py --no-hotkey``; yield its port.

    ``backend_env=None`` removes HARK_HTTP_BACKEND (the default flip
    subject); otherwise the env var is set to the given value.
    A throwaway HARK_HOME keeps the subprocess off the real profile.
    """
    port = _free_port()
    home = tmp_path / "hark_home"
    home.mkdir(parents=True, exist_ok=True)
    env = dict(_os.environ)
    env["HARK_HOME"] = str(home)
    env.pop("HARK_AUTH_TOKEN", None)
    if backend_env is None:
        env.pop("HARK_HTTP_BACKEND", None)
    else:
        env["HARK_HTTP_BACKEND"] = backend_env
    proc = _subprocess.Popen(
        [sys.executable, "hark_serve.py", "--port", str(port), "--no-hotkey"],
        cwd=str(ROOT), env=env,
        stdout=_subprocess.PIPE, stderr=_subprocess.STDOUT, text=True,
    )
    try:
        deadline = _time.time() + 15
        while _time.time() < deadline:
            if proc.poll() is not None:
                out = ""
                try:
                    out = proc.stdout.read() if proc.stdout else ""
                except Exception:
                    pass
                raise AssertionError(
                    f"hark_serve.py exited early rc={proc.returncode}:\n{out}"
                )
            try:
                status, _h, _c, _b = _request(port, "GET", "/api/plugins/hark/status")
                if status == 200:
                    break
            except OSError:
                pass
            _time.sleep(0.25)
        else:
            raise AssertionError("hark_serve.py subprocess never became ready")
        yield port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)


@pytest.fixture()
def main_default_server(tmp_path):
    yield from _spawn_main(None, tmp_path)


@pytest.fixture()
def main_fastapi_server(tmp_path):
    # Task 8: skip cleanly (before spawning) when the fastapi family is
    # absent/incomplete in the env (e.g. the clean-env proof moves
    # .devdeps/fastapi aside). Probe the full family on sys.path: a lone
    # site-packages fastapi without uvicorn would die mid-spawn.
    _needed = ("fastapi", "starlette", "uvicorn", "pydantic")
    if any(importlib.util.find_spec(m) is None for m in _needed):
        pytest.skip("fastapi-family backend unavailable in this env")
    yield from _spawn_main("fastapi", tmp_path)


def test_main_default_backend_is_stdlib(main_default_server):
    port = main_default_server
    # Backend identity: stdlib ThreadingHTTPServer, not uvicorn.
    status, hdrs, _c, _b = _request(port, "GET", "/api/plugins/hark/status")
    assert status == 200
    server_hdr = hdrs.get("server", "")
    assert server_hdr.startswith("hark-stdlib/"), server_hdr
    assert "uvicorn" not in server_hdr.lower()

    status, _h, _c, body = _request(port, "GET", "/")
    assert status == 200
    assert body

    status, _h, _c, body = _request(port, "GET", "/api/plugins/hark/status")
    assert status == 200
    payload = json.loads(body)
    assert "settings" in payload

    status, _h, _c, body = _request(port, "GET", "/app.js")
    assert status == 200
    assert body

    # Task 8 M2: traversal guard on the main() stdlib default path.
    status, _h, _c, body = _request(port, "GET", "/js/../hark_api.py")
    assert status == 404
    assert json.loads(body) == {"detail": "JS asset not found"}

    status, _h, _c, body = _request(
        port, "POST", "/api/plugins/hark/setup/credentials",
        body=json.dumps({}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert status == 403


def test_main_fastapi_fallback_backend(main_fastapi_server):
    # Task 8: skip cleanly when the fastapi family is absent/incomplete
    # in the env (fixture normally skips first). Default-backend behavior
    # unchanged.
    _needed = ("fastapi", "starlette", "uvicorn", "pydantic")
    if any(importlib.util.find_spec(m) is None for m in _needed):
        pytest.skip("fastapi-family backend unavailable in this env")
    port = main_fastapi_server
    status, hdrs, _c, body = _request(port, "GET", "/api/plugins/hark/status")
    assert status == 200
    assert hdrs.get("server", "").lower().startswith("uvicorn")
    assert "settings" in json.loads(body)

    # 404 detail identical on both backends (R-T7-2 wire pin).
    status, _h, _c, body = _request(port, "GET", "/js/../hark_api.py")
    assert status == 404
    assert json.loads(body) == {"detail": "JS asset not found"}


# --------------------------------------------------------------------------
# Task 8: zero-dependency import-block proof
#
# A fresh subprocess where every fastapi-family import raises ImportError
# (meta_path blocker installed before any hark import). The stdlib default
# path must import and serve with the whole family absent. Pre-refactor
# this FAILS: hark_serve imported fastapi at module level (:36-37).
# --------------------------------------------------------------------------

_IMPORT_BLOCK_SCRIPT = "\n".join([
    "import sys, threading",
    "sys.path.insert(0, r'''ROOT_PLACEHOLDER''')",
    "BANNED = {'fastapi', 'starlette', 'uvicorn', 'pydantic', 'httpx', 'h11'}",
    "class _Blocker:",
    "    def find_spec(self, fullname, path=None, target=None):",
    "        if fullname.split('.')[0] in BANNED:",
    "            raise ImportError(f'banned import blocked: {fullname}')",
    "        return None",
    "sys.meta_path.insert(0, _Blocker())",
    "import hark_api, hark_serve",
    "api = hark_serve._load_plugin_api()",
    "core = api._core()",
    "core.COMMAND_BUS = hark_serve.COMMAND_BUS",
    "from hark.http import Router",
    "from http.server import ThreadingHTTPServer",
    "api_router = Router(prefix='/api/plugins/hark')",
    "api_router.include_router(api.router)",
    "handler = hark_serve.make_stdlib_handler(",
    "    [hark_serve.create_static_router(core), api_router],",
    "    host='127.0.0.1', auth_token='', core=core)",
    "server = ThreadingHTTPServer(('127.0.0.1', 0), handler)",
    "threading.Thread(target=server.serve_forever, daemon=True).start()",
    "leaked = sorted(m for m in BANNED if m in sys.modules)",
    "print(f'READY {server.server_address[1]} leaked={leaked}', flush=True)",
    "server.serve_forever()",
])


def test_import_block_stdlib_default_path_without_fastapi_family(tmp_path):
    home = tmp_path / "hark_home"
    home.mkdir(parents=True, exist_ok=True)
    env = dict(_os.environ)
    env["HARK_HOME"] = str(home)
    env.pop("HARK_HTTP_BACKEND", None)
    script = _IMPORT_BLOCK_SCRIPT.replace("ROOT_PLACEHOLDER", str(ROOT).replace("\\", "\\\\"))
    proc = _subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=str(ROOT), env=env,
        stdout=_subprocess.PIPE, stderr=_subprocess.STDOUT, text=True,
    )
    try:
        port = None
        leaked = None
        lines = []
        deadline = _time.time() + 30
        while _time.time() < deadline:
            line = proc.stdout.readline() if proc.stdout else ""
            if not line:
                break
            lines.append(line.rstrip())
            if line.startswith("READY "):
                parts = line.split()
                port = int(parts[1])
                leaked = parts[2] if len(parts) > 2 else "?"
                break
        assert port is not None, (
            f"import-block subprocess never became READY "
            f"(rc={proc.poll()}):\n" + "\n".join(lines)
        )
        assert leaked == "leaked=[]", f"banned modules leaked into sys.modules: {leaked}"
        status, hdrs, _c, body = _request(port, "GET", "/api/plugins/hark/status")
        assert status == 200
        assert hdrs.get("server", "").startswith("hark-stdlib/")
        assert "settings" in json.loads(body)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)


def test_main_unknown_backend_exits_2(tmp_path):
    # Task 8 M1: bogus HARK_HTTP_BACKEND fails loud (rc=2, clear stderr,
    # nothing listening) instead of silently serving.
    port = _free_port()
    home = tmp_path / "hark_home"
    home.mkdir(parents=True, exist_ok=True)
    env = dict(_os.environ)
    env["HARK_HOME"] = str(home)
    env["HARK_HTTP_BACKEND"] = "bogus"
    done = _subprocess.run(
        [sys.executable, "hark_serve.py", "--port", str(port), "--no-hotkey"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 2, done.stdout + done.stderr
    assert "unknown HARK_HTTP_BACKEND" in done.stderr
    with pytest.raises(OSError):
        with _socket.create_connection(("127.0.0.1", port), timeout=2):
            pass


@pytest.mark.parametrize(
    "header_val,expected_prefix",
    [
        ("-1", "HTTP/1.1 400"),
        ("abc", "HTTP/1.1 400"),
        (str(64 * 1024 * 1024), "HTTP/1.1 413"),
    ],
)
def test_content_length_validation_returns_400_and_413(live, header_val, expected_prefix):
    import socket

    port, _core, _commands, _serve = live
    _sid, ui_token, cookie = _get_session(port)
    cookie_pair = cookie.split(";", 1)[0]
    raw_req = (
        f"POST /api/plugins/hark/commands HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Origin: http://127.0.0.1:{port}\r\n"
        f"Cookie: {cookie_pair}\r\n"
        f"X-Hark-UI-Token: {ui_token}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {header_val}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(raw_req)
        raw = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            raw += chunk
    text = raw.decode("utf-8", "replace")
    assert text.startswith(expected_prefix), text[:200]

