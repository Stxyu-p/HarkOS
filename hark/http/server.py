"""Stdlib ``ThreadingHTTPServer`` adapter — the zero-dependency server.

``make_handler(routers, *, host, auth_token, core)`` builds a
``BaseHTTPRequestHandler`` subclass. Every HTTP verb (GET/HEAD/POST/PUT/
PATCH/DELETE/OPTIONS) funnels into one ``_handle()``:

1. build a ``Request`` from the socket state (``self.path`` carries the
   query string; ``self.headers`` is ``email.message``-shaped, which our
   ``Headers`` accepts; cookies are parsed by ``Request`` itself;
   ``client_host`` comes from ``self.client_address[0]``);
2. run the **pre-dispatch auth gate** (``enforce_write_boundary`` from
   ``hark_serve`` — the single shared rule, also used by the FastAPI
   middleware) — it runs for *every* method and path, so 404/405/static
   fallthrough can never bypass it (plan Review Focus #4);
3. dispatch through the routers in order — a router that has no match for
   the method+path (``router.match(...) is None``) defers to the next;
   the last router's 404/405 answer is what the client sees;
4. write the ``Response``: status line, headers (``Content-Length`` always
   set from the wire body), gzip when the client sent the ``gzip``
   ``Accept-Encoding`` token and the body is >= 1024 bytes (mirrors the
   ``GZipMiddleware(minimum_size=1024)`` the FastAPI app used), then the
   body bytes. ``HEAD`` advertises the GET ``Content-Length`` but sends
   no body, per RFC 9110.

``serve(host, port, handler_factory)`` opens a ``ThreadingHTTPServer`` and
blocks in ``serve_forever()``; call ``shutdown()`` from another thread to
stop it cleanly (``KeyboardInterrupt`` also exits cleanly).

Body framing notes (deliberate stdlib limitations):

- Request bodies are read by ``Content-Length`` only. ``http.client`` and
  browsers send it for the API's JSON POSTs, so this covers the real UI.
- ``Transfer-Encoding: chunked`` requests get **411 Length Required**:
  the stdlib server cannot de-chunk, and silently treating the body as
  empty could let a write through with a forged empty payload. A client
  that wants chunked uploads must buffer and send ``Content-Length``.

Logging: routine request logging is silenced (``log_message`` is a no-op —
the old uvicorn ran at ``log_level="warning"``). Real handler exceptions
are **not** silenced: the router already logs them with a traceback, and
the adapter logs anything that escapes dispatch, then answers a plain 500
so the socket never hangs half-open.
"""

from __future__ import annotations

import gzip
import logging
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Optional

from .request import Request
from .response import HttpError, Response, json_response
from .router import Router

logger = logging.getLogger(__name__)

_GZIP_MIN_SIZE = 1024

# The shared auth gate signature (defined in ``hark_serve`` — the
# composition root). ``make_handler`` accepts the gate as a callable so
# this package stays stdlib-only: no ``import hark_serve`` here; the caller
# injects ``hark_serve.enforce_write_boundary`` (partially applied with the
# bind facts below).
EnforceFn = Callable[..., Optional[tuple[int, str]]]


def _accepts_gzip(accept_encoding: str) -> bool:
    """True when ``gzip`` appears as a token (``xgzip`` does not count)."""
    for part in str(accept_encoding or "").split(","):
        token = part.strip().split(";", 1)[0].strip().lower()
        if token == "gzip":
            return True
    return False


def _reason_phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return ""


def _is_loopback(host: str) -> bool:
    """Bind-side loopback test (mirrors ``hark_serve.is_loopback_host``)."""
    import ipaddress

    bind_host = str(host or "127.0.0.1").strip()
    try:
        address = ipaddress.ip_address(bind_host)
        mapped = getattr(address, "ipv4_mapped", None)
        return address.is_loopback or bool(mapped and mapped.is_loopback)
    except ValueError:
        return bind_host.lower() == "localhost"


def _local_default_enforce(core: Any):
    """Gate fallback for isolated unit tests (production injects the shared rule)."""

    def _enforce_default(request: Request):
        import ipaddress

        try:
            client = ipaddress.ip_address(str(request.client.host or ""))
            mapped = getattr(client, "ipv4_mapped", None)
            client_loopback = client.is_loopback or bool(mapped and mapped.is_loopback)
        except ValueError:
            client_loopback = False
        verb = str(request.method or "").upper()
        if verb in {"GET", "HEAD", "OPTIONS"}:
            return None
        if not client_loopback:
            return 403, "This HARK server accepts requests from this device only."
        origin = str(request.headers.get("origin") or "")
        if origin:
            from urllib.parse import urlsplit

            if (urlsplit(origin).hostname or "").lower() not in {"localhost", "127.0.0.1", "::1"}:
                return 403, "Cross-origin writes are forbidden."
        session_id = request.cookies.get("hark_ui_session")
        ui_token = request.headers.get("x-hark-ui-token")
        if not core.UI_SESSIONS.verify(session_id, ui_token):
            return 403, "A verified HARK UI session is required."
        return None

    _enforce_default._is_local_default = True  # type: ignore[attr-defined]
    return _enforce_default


def make_handler(
    routers: Iterable[Router],
    *,
    host: str,
    auth_token: str,
    core: Any,
    enforce_fn: Optional[EnforceFn] = None,
) -> type[BaseHTTPRequestHandler]:
    """Build a request-handler class bound to ``routers`` + the auth gate.

    ``host``/``auth_token`` are the *bind* values (validated by the caller —
    ``hark_serve.make_stdlib_handler``). ``core`` supplies
    ``UI_SESSIONS.verify``. ``enforce_fn`` is the shared gate, injected by
    the composition root (``hark_serve.enforce_write_boundary`` partially
    applied / wrapped with the bind facts) so this package never imports
    ``hark_serve`` — the zero-dependency AST test forbids it. When omitted,
    a small local default mirrors the boundary for isolated unit tests;
    production wiring always passes the shared rule, so there is exactly
    one copy of it in the running server.
    """
    router_list = list(routers)

    if enforce_fn is None:
        enforce_fn = _local_default_enforce(core)

    def _enforce(request: Request):
        # Injected gate: called with the full fact set (the shared rule's
        # signature). The local default takes only the request — branch on
        # its marker attribute so production wiring never depends on it.
        if getattr(enforce_fn, "_is_local_default", False):
            return enforce_fn(request)  # type: ignore[operator]
        return enforce_fn(  # type: ignore[misc]
            request.method,
            request.client.host,
            request.headers,
            request.cookies,
            host_loopback=_is_loopback(host),
            bearer_token=auth_token,
            verify_fn=core.UI_SESSIONS.verify,
        )

    class _Handler(BaseHTTPRequestHandler):
        # HTTP/1.1 keep-alive is safe: every response carries an exact
        # Content-Length (0 for 304/HEAD-error bodies), so framing is
        # unambiguous. Browsers open many parallel connections anyway.
        protocol_version = "HTTP/1.1"
        server_version = "hark-stdlib/1.0"

        # -- verb funnel ---------------------------------------------------
        def do_GET(self):
            self._handle()

        def do_HEAD(self):
            self._handle()

        def do_POST(self):
            self._handle()

        def do_PUT(self):
            self._handle()

        def do_PATCH(self):
            self._handle()

        def do_DELETE(self):
            self._handle()

        def do_OPTIONS(self):
            self._handle()

        # -- plumbing --------------------------------------------------------
        def log_message(self, format, *args):  # noqa: A003 - stdlib name
            """Silence routine access logs (uvicorn parity: warning level)."""
            return None

        def _read_body(self) -> Optional[bytes]:
            """Read the request body by Content-Length; None means 'answered'."""
            transfer_encoding = self.headers.get("Transfer-Encoding", "")
            if "chunked" in transfer_encoding.lower():
                self._write_response(
                    json_response({"detail": "Chunked request bodies are not supported"}, status=411),
                    head_only=False,
                )
                return None
            raw_length = self.headers.get("Content-Length", "")
            try:
                length = int(raw_length) if raw_length else 0
            except ValueError:
                length = 0
            if length <= 0:
                return b""
            return self.rfile.read(length)

        def _build_request(self, body: bytes) -> Request:
            client_host = self.client_address[0] if self.client_address else ""
            return Request(
                method=self.command,
                path=self.path,
                headers=self.headers,
                client_host=client_host,
                body=body,
            )

        def _dispatch(self, request: Request) -> Response:
            """First router with a method+path match wins; else the first
            router's canonical 404/405. ``match`` peeking (instead of
            dispatch-and-check-status) keeps a handler's own 404 — the JS
            traversal guard — from falling through to the next router."""
            path = str(request.path or "/").split("?", 1)[0]
            method = str(request.method or "GET").upper()
            for router in router_list:
                if router.match(method, path) is not None:
                    return router.dispatch(request)
            if router_list:
                return router_list[0].dispatch(request)
            return json_response({"detail": "Not Found"}, status=404)

        def _handle(self) -> None:
            try:
                body = self._read_body()
                if body is None:  # 411 already written (chunked request)
                    return
                request = self._build_request(body)
                rejection = _enforce(request)
                if rejection is not None:
                    status, detail = rejection
                    response = json_response({"detail": detail}, status=status)
                else:
                    response = self._dispatch(request)
            except Exception:
                logger.exception(
                    "Unhandled error serving %s %s", getattr(self, "command", "?"), getattr(self, "path", "?")
                )
                try:
                    response = json_response({"detail": "Internal Server Error"}, status=500)
                except Exception:
                    return
            self._write_response(response, head_only=self.command == "HEAD")

        def _write_response(self, response: Response, *, head_only: bool) -> None:
            body = response.body or b""
            status = int(response.status_code)
            out_body = body
            headers = response.headers
            wants_gzip = (
                not head_only
                and status != 304
                and len(body) >= _GZIP_MIN_SIZE
                and _accepts_gzip(self.headers.get("Accept-Encoding", ""))
                # Never re-encode a body the handler already encoded.
                and "content-encoding" not in headers
            )
            if wants_gzip:
                out_body = gzip.compress(body)
                headers.set("Content-Encoding", "gzip")
            # Content-Length always reflects the wire body; for HEAD it
            # advertises the (unsent) GET length, which clients rely on.
            headers.set("Content-Length", str(len(out_body)))

            self.send_response(status, _reason_phrase(status) or None)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            if out_body and not head_only:
                self.wfile.write(out_body)

    return _Handler


def _make_server(host: str, port: int, handler_cls) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, int(port)), handler_cls)
    # Daemon request threads: a stuck client can never block interpreter
    # exit, and shutdown() never waits on live connections.
    server.daemon_threads = True
    return server


def serve(
    host: str,
    port: int,
    handler_factory: Callable[[], type[BaseHTTPRequestHandler]],
) -> ThreadingHTTPServer:
    """Serve forever on ``(host, port)``; shut down via ``server.shutdown()``.

    ``handler_factory`` is called once to produce the handler class (the
    ``partial`` around :func:`make_handler` in practice). Returns the
    server instance after ``serve_forever`` exits (Ctrl+C or shutdown()
    from another thread), so callers can run cleanup in a ``finally``.
    """
    handler_cls = handler_factory()
    server = _make_server(host, port, handler_cls)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return server


def serve_in_thread(
    host: str,
    port: int,
    handler_factory: Callable[[], type[BaseHTTPRequestHandler]],
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """Start serving on a daemon thread (tests; embedders that manage lifetime).

    Returns ``(server, thread)``; call ``server.shutdown()`` then
    ``thread.join()`` to stop cleanly.
    """
    handler_cls = handler_factory()
    server = _make_server(host, port, handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


__all__ = ["make_handler", "serve", "serve_in_thread"]
