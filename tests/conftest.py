"""Shared fixtures: a throwaway standalone HARK_HOME per test (zero Hermes dependency)."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Task 6 complete: every former TestClient/create_app user now talks to a
# real loopback stdlib server (serve_router / serve_app fixtures below), so
# the Task 5 include_router compat patch is gone -- it would otherwise mask
# regressions. hark_fastapi_compat itself stays until the Task 7 flip
# (production still mounts it via hark_serve.create_app).


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated standalone HARK_HOME directory with config.json and optional env keys."""
    for name in ("GEMINI_LIVE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "HARK_KEYS_PATH"):
        monkeypatch.delenv(name, raising=False)
    h = tmp_path / "home"
    (h / "memories").mkdir(parents=True)
    monkeypatch.setenv("HARK_HOME", str(h))
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    def write(config: str = "", env: str = "") -> Path:
        # Accept legacy YAML snippets or JSON in existing tests without breaking callers.
        cfg_obj = {}
        if config.strip().startswith("{"):
            try:
                cfg_obj = json.loads(config)
            except ValueError:
                cfg_obj = {}
        (h / "config.json").write_text(json.dumps(cfg_obj), encoding="utf-8")
        (h / ".env").write_text(env, encoding="utf-8")
        for name in ("GEMINI_LIVE_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        for line in env.splitlines():
            raw = line.strip()
            if not raw or raw.startswith("#") or "=" not in raw:
                continue
            k, v = raw.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k:
                monkeypatch.setenv(k, v)
        return h

    write()
    h_obj = type("Home", (), {"path": h, "write": staticmethod(write)})
    yield h_obj


@pytest.fixture
def core():
    import hark_core
    mod = importlib.reload(hark_core)
    # Scope grants are process-global singletons; clear them so a grant from
    # one test cannot silently approve a mutating tool in the next.
    try:
        mod.APPROVAL_SCOPES.clear()
    except Exception:
        pass
    try:
        mod.APPROVAL_QUEUE.clear()
    except Exception:
        pass
    return mod


# ---------------------------------------------------------------------------
# Task 6: real stdlib-server client (replaces fastapi TestClient).
#
# LiveServerClient speaks HTTP over a real socket (http.client) to a
# ThreadingHTTPServer bound to an ephemeral loopback port in a thread.
# The startup pattern is lifted from tests/test_http_server.py's
# _start_server/_request (Task 4 review) and generalized: two builder
# shapes mirror the two app shapes the migrated tests used --
# ``serve_router`` (bare hark_api router, no auth gate: test_api,
# test_wave2_api_ui, test_setup_api) and ``serve_app`` (full standalone:
# static router + api router behind the shared write-boundary gate,
# composed directly as validate_bind + make_handler(enforce_fn=...):
# test_hotkey, test_standalone, test_v3_api, test_v3_settings_overlay,
# test_p0_approval_security). hark_serve.make_stdlib_handler is NOT used
# by the fixtures: it intentionally does not forward the ``client_host``
# test seam (Task 7 rewires main()/make_stdlib_handler if ever needed).
# ``client_host=`` stamps the request's client IP (the TestClient
# ``client=`` analogue) for the P0 non-loopback branch tests.
# ---------------------------------------------------------------------------

import http.client as _http_client
import threading as _threading
from http.server import ThreadingHTTPServer as _ThreadingHTTPServer
from urllib.parse import quote as _quote


class CaseInsensitiveDict(dict):
    """dict with case-insensitive keys (stored lowercased) -- response.headers."""

    def __init__(self, data=None):
        super().__init__()
        for k, v in (data or {}).items():
            self[str(k).lower()] = v

    def __setitem__(self, key, value):
        super().__setitem__(str(key).lower(), value)

    def __getitem__(self, key):
        return super().__getitem__(str(key).lower())

    def get(self, key, default=None):
        return super().get(str(key).lower(), default)

    def __contains__(self, key):
        return super().__contains__(str(key).lower())


def _merge_headers(*sources):
    merged = CaseInsensitiveDict()
    for src in sources:
        if src:
            for k, v in dict(src).items():
                merged[str(k)] = v
    return merged


def _percent_encode_path(path):
    """UTF-8 percent-encode raw non-ASCII bytes in path/query (browsers do)."""
    safe = "/:?&=+%#@~`!$'()*,;[]\\-._"
    return _quote(str(path), safe=safe)


def _parse_set_cookie(header_value):
    first = str(header_value).split(";", 1)[0]
    name, sep, value = first.partition("=")
    if not sep:
        return None, None
    return name.strip(), value.strip().strip('"')


class ClientResponse:
    """httpx-shaped response surface the migrated tests actually use.

    Buffered mode (regular requests): ``content`` is already read.
    Stream mode (``client.stream(...)``): ``live`` is the open
    ``http.client.HTTPResponse``; iterators read from it incrementally
    (incremental UTF-8 decoding, so a multi-byte character split across
    chunks never corrupts), accumulating into the same buffer so
    ``.content``/``.text`` reflect everything consumed plus whatever a
    later ``__exit__`` drains.
    """

    def __init__(self, status_code, headers, content=b"", live=None):
        self.status_code = status_code
        self.headers = CaseInsensitiveDict(headers)
        self._buffer = bytearray(content)
        self._live = live
        self._decoder = None

    def _drain(self):
        if self._live is None:
            return
        while True:
            chunk = self._live.read(65536)
            if not chunk:
                break
            self._buffer.extend(chunk)
        self._live = None

    @property
    def content(self):
        self._drain()
        return bytes(self._buffer)

    @content.setter
    def content(self, value):
        if isinstance(value, str):
            value = value.encode("utf-8")
        self._buffer = bytearray(value or b"")

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)

    def _live_chunks(self, chunk_size):
        while self._live is not None:
            chunk = self._live.read(chunk_size)
            if not chunk:
                self._live = None
                break
            self._buffer.extend(chunk)
            yield chunk

    def iter_text(self, chunk_size=8192):
        if self._live is None:
            data = bytes(self._buffer)
            for i in range(0, len(data), chunk_size):
                yield data[i:i + chunk_size].decode("utf-8", errors="replace")
            return
        import codecs
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        for chunk in self._live_chunks(chunk_size):
            yield decoder.decode(chunk)
        tail = decoder.decode(b"", final=True)
        if tail:
            yield tail

    def iter_lines(self):
        pending = ""
        for piece in self.iter_text():
            pending += piece
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                yield line.rstrip("\r")
        if pending:
            yield pending.rstrip("\r")

    def iter_bytes(self, chunk_size=8192):
        if self._live is None:
            data = bytes(self._buffer)
            for i in range(0, len(data), chunk_size):
                yield data[i:i + chunk_size]
            return
        yield from self._live_chunks(chunk_size)

    def read(self):
        """httpx-style: drain remaining body and return it (stream mode)."""
        self._drain()
        return bytes(self._buffer)

    def close(self):
        if self._live is not None:
            try:
                self._live.close()
            except Exception:
                pass
            self._live = None

    def __repr__(self):
        return f"ClientResponse({self.status_code})"


class LiveServerClient:
    """TestClient-like client over a real loopback stdlib server.

    One client == one server instance (own ephemeral port, own cookie
    jar) -- mirroring TestClient(app, client=(host, port)) per-tuple
    isolation the P0 tests rely on. Servers shut down at fixture
    teardown; ``close()`` is idempotent.
    """

    def __init__(self, server, thread, client_host=None):
        self.server = server
        self.thread = thread
        self.port = server.server_address[1]
        self.client_host = client_host
        self.headers = CaseInsensitiveDict()
        self.cookies = {}
        self._closed = False

    # -- plumbing ----------------------------------------------------------
    def _open(self, method, path, json_body=None, headers=None, cookies=None, data=None):
        conn = _http_client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        merged = _merge_headers(self.headers, headers)
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            if "content-type" not in merged:
                merged["Content-Type"] = "application/json"
        elif data is not None:
            body = data.encode("utf-8") if isinstance(data, str) else data
        else:
            body = None
        jar = dict(self.cookies)
        if cookies:
            jar.update(dict(cookies))
        if jar and "cookie" not in merged:
            merged["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        conn.request(method, _percent_encode_path(path), body=body, headers=dict(merged))
        return conn

    def _harvest_cookies(self, resp_headers):
        for name, value in resp_headers:
            if name.lower() == "set-cookie":
                cname, cvalue = _parse_set_cookie(value)
                if cname:
                    self.cookies[cname] = cvalue

    def request(self, method, path, json=None, headers=None, cookies=None, data=None, **_kw):
        conn = self._open(method, path, json_body=json, headers=headers, cookies=cookies, data=data)
        try:
            resp = conn.getresponse()
            body = resp.read()
            resp_headers = resp.getheaders()
            self._harvest_cookies(resp_headers)
            hdrs = {}
            for k, v in resp_headers:
                hdrs[k] = v
            return ClientResponse(resp.status, hdrs, body)
        finally:
            conn.close()

    def stream(self, method, path, json=None, headers=None, cookies=None, data=None, **_kw):
        """Context manager yielding a live-streaming response (SSE)."""
        client = self

        class _Stream:
            def __enter__(self):
                self._conn = client._open(method, path, json_body=json, headers=headers, cookies=cookies, data=data)
                self._resp = self._conn.getresponse()
                client._harvest_cookies(self._resp.getheaders())
                hdrs = {}
                for k, v in self._resp.getheaders():
                    hdrs[k] = v
                self.response = ClientResponse(self._resp.status, hdrs, live=self._resp)
                return self.response

            def __exit__(self, *exc):
                try:
                    self.response.read()
                except Exception:
                    pass
                finally:
                    self.response.close()
                    self._conn.close()
                return False

        return _Stream()

    # -- verbs -------------------------------------------------------------
    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def put(self, path, **kw):
        return self.request("PUT", path, **kw)

    def patch(self, path, **kw):
        return self.request("PATCH", path, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def head(self, path, **kw):
        return self.request("HEAD", path, **kw)

    def options(self, path, **kw):
        return self.request("OPTIONS", path, **kw)

    # -- lifecycle ---------------------------------------------------------
    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass
        self.thread.join(timeout=5)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _AllowAllCore:
    """Gate core for bare servers: allows everything, verifies nothing."""

    class UI_SESSIONS:
        @staticmethod
        def verify(session_id, ui_token):
            return True


def _start_live_server(handler_cls):
    server = _ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.daemon_threads = True
    thread = _threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def serve_router():
    """Factory: bare hark_api router on a real loopback server (no auth gate).

    ``serve_router(api_mod, client_host=None)`` mounts ``api_mod.router``
    under ``/api/plugins/hark`` -- the stdlib twin of
    ``FastAPI(); app.include_router(module.router, prefix=...)``.
    """
    from hark.http import Router
    from hark.http.server import make_handler

    clients = []

    def factory(api_mod, client_host=None, prefix="/api/plugins/hark"):
        router = Router(prefix=prefix)
        router.include_router(api_mod.router)
        handler_cls = make_handler(
            [router], host="127.0.0.1", auth_token="", core=_AllowAllCore(),
            enforce_fn=lambda *a, **kw: None, host_loopback=True, client_host=client_host,
        )
        server, thread = _start_live_server(handler_cls)
        client = LiveServerClient(server, thread, client_host=client_host)
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.close()


@pytest.fixture
def serve_app():
    """Factory: full standalone app (static + api) behind the real auth gate.

    ``serve_app(serve_mod, api_mod, host=..., auth_token=...,
    client_host=...)`` mirrors ``serve.create_app(host=...,
    auth_token=...)`` + ``TestClient(app, client=(client_host, port))``:
    routers are ``create_static_router(core)`` + the api router mounted
    under ``/api/plugins/hark``, gated by a composition built directly
    here (``validate_bind`` + ``make_handler`` with the shared
    ``enforce_write_boundary`` as ``enforce_fn``). ``client_host`` stamps
    the request client IP (TestClient ``client=`` analogue).
    ``hark_serve.make_stdlib_handler`` is intentionally NOT called: it
    does not forward the ``client_host`` test seam (Task 7 rewires
    main()/make_stdlib_handler if ever needed); the composition here is
    otherwise identical to it.
    """
    clients = []

    def factory(serve_mod, api_mod=None, *, host="127.0.0.1", auth_token=None, client_host=None):
        if api_mod is None:
            api_mod = serve_mod._load_plugin_api()
        core = api_mod._core()
        core.COMMAND_BUS = serve_mod.COMMAND_BUS
        static_router = serve_mod.create_static_router(core, commands=serve_mod.COMMAND_BUS)
        from hark.http import Router
        from hark.http.server import make_handler

        api_router = Router(prefix="/api/plugins/hark")
        api_router.include_router(api_mod.router)
        bind_host, host_loopback, bearer_token = serve_mod.validate_bind(host, auth_token)
        handler_cls = make_handler(
            [static_router, api_router], host=bind_host, auth_token=bearer_token, core=core,
            enforce_fn=serve_mod.enforce_write_boundary, host_loopback=host_loopback,
            client_host=client_host,
        )
        server, thread = _start_live_server(handler_cls)
        client = LiveServerClient(server, thread, client_host=client_host)
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.close()


@pytest.fixture
def serve_full_app(serve_app):
    """Alias of :func:`serve_app` (readability at full-app call sites)."""
    return serve_app
