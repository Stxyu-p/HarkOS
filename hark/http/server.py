"""Stdlib ``ThreadingHTTPServer`` adapter — the zero-dependency server.

``make_handler(routers, *, host, auth_token, core, enforce_fn,
host_loopback)`` builds a ``BaseHTTPRequestHandler`` subclass. Every HTTP
verb (GET/HEAD/POST/PUT/PATCH/DELETE/OPTIONS) funnels into one ``_handle()``:

1. build a ``Request`` from the socket state (``self.path`` carries the
   query string; ``self.headers`` is ``email.message``-shaped, which our
   ``Headers`` accepts; cookies are parsed by ``Request`` itself;
   ``client_host`` comes from ``self.client_address[0]``);
2. run the **pre-dispatch auth gate** (``enforce_write_boundary`` from
   ``hark_serve`` — the single shared rule, also used by the FastAPI
   middleware) — it runs for *every* method and path, so 404/405/static
   fallthrough can never bypass it (plan Review Focus #4);
3. dispatch through the routers in order — the first router whose
   ``router.match(method, path)`` peek hits wins; when no router matches,
   the FIRST router's ``dispatch`` produces the canonical 404/405;
4. write the result: a ``StreamResponse`` marker (Task 4) is streamed
   chunk-by-chunk with ``Transfer-Encoding: chunked`` framing — async
   generators are driven on a private event loop owned by this handler
   thread (``asyncio.run`` per stream; the handler thread never has a
   running loop), sync iterators/file-likes/bytes are written directly;
   an ``HttpError`` raised *before* the first chunk becomes that status
   (headers not yet sent), after the first chunk the stream simply ends
   (status already committed) with a warning log; a client disconnect
   mid-stream (``BrokenPipeError``/``ConnectionResetError``) ends the
   stream silently at debug level — streaming frames are flushed per
   chunk so a disconnect surfaces on the very next write. A buffered
   ``Response`` keeps the Task 3 behavior: status line, headers
   (``Content-Length`` always set from the wire body), gzip when the
   client sent the ``gzip`` ``Accept-Encoding`` token and the body is
   >= 1024 bytes (mirrors the ``GZipMiddleware(minimum_size=1024)`` the
   FastAPI app used), then the body bytes. ``HEAD`` advertises the GET
   ``Content-Length`` but sends no body, per RFC 9110 (for streams it
   commits the headers and closes the source without writing chunks).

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
so the socket never hangs half-open. The one deliberate exception is a
client disconnect mid-stream: it is normal client behavior, logged at
debug level only, never a traceback and never a 500 (ruling 5) —
streaming frames are flushed per chunk so the disconnect surfaces on
the very next write instead of being buffered into a late failure.
"""

from __future__ import annotations

import asyncio
import gzip
import inspect
import logging
import queue
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Optional

from .headers import Headers
from .request import Request
from .response import HttpError, Response, json_response
from .router import Router
from .stream import StreamResponse, iter_chunks

logger = logging.getLogger(__name__)

_GZIP_MIN_SIZE = 1024
_MAX_REQUEST_BODY_BYTES = 32 * 1024 * 1024
_HANDLER_SOCKET_TIMEOUT_S = 30.0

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


def make_handler(
    routers: Iterable[Router],
    *,
    host: str,
    auth_token: str,
    core: Any,
    enforce_fn: EnforceFn,
    host_loopback: bool,
    client_host: str | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Build a request-handler class bound to ``routers`` + the auth gate.

    ``host``/``auth_token`` are the *bind* values (validated by the caller —
    ``hark_serve.make_stdlib_handler``); ``host_loopback`` is the bind-side
    loopback fact ``validate_bind`` already computed. ``core`` supplies
    ``UI_SESSIONS.verify``. ``enforce_fn`` and ``host_loopback`` are
    REQUIRED and injected by the composition root
    (``hark_serve.enforce_write_boundary`` + the bind facts) so this
    package never imports ``hark_serve`` — the zero-dependency AST test
    forbids it — and so exactly one copy of the write-boundary rule
    exists: this adapter holds no auth logic of its own.

    ``client_host`` is a test-only seam (the stdlib analogue of
    TestClient's ``client=`` parameter): when given, every request is
    stamped with this client IP instead of the socket peer's, so tests
    can exercise the non-loopback branches from a loopback-socket
    server. Production never passes it; the real socket peer stays
    authoritative.
    """
    router_list = list(routers)

    def _enforce(request: Request):
        # The injected shared gate, always called with the full fact set.
        return enforce_fn(  # type: ignore[misc]
            request.method,
            request.client.host,
            request.headers,
            request.cookies,
            host_loopback=host_loopback,
            bearer_token=auth_token,
            verify_fn=core.UI_SESSIONS.verify,
        )

    class _Handler(BaseHTTPRequestHandler):
        # HTTP/1.1 keep-alive is safe: every response carries an exact
        # Content-Length (0 for 304/HEAD-error bodies), so framing is
        # unambiguous. A bounded socket timeout keeps idle keep-alive sockets
        # from pinning worker threads indefinitely.
        protocol_version = "HTTP/1.1"
        server_version = "hark-stdlib/1.0"
        timeout = _HANDLER_SOCKET_TIMEOUT_S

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
            raw_length = str(self.headers.get("Content-Length", "") or "").strip()
            if not raw_length:
                return b""
            try:
                length = int(raw_length)
            except ValueError:
                self._write_response(
                    json_response({"detail": "Invalid Content-Length header"}, status=400),
                    head_only=False,
                )
                return None
            if length < 0:
                self._write_response(
                    json_response({"detail": "Invalid negative Content-Length header"}, status=400),
                    head_only=False,
                )
                return None
            if length > _MAX_REQUEST_BODY_BYTES:
                self._write_response(
                    json_response({"detail": "Request body too large"}, status=413),
                    head_only=False,
                )
                return None
            if length == 0:
                return b""
            return self.rfile.read(length)

        def _build_request(self, body: bytes) -> Request:
            stamped = client_host if client_host is not None else (self.client_address[0] if self.client_address else "")
            return Request(
                method=self.command,
                path=self.path,
                headers=self.headers,
                client_host=stamped,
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
            self._write_result(response, head_only=self.command == "HEAD")

        # -- streaming (Task 4) ----------------------------------------------

        _STREAM_DONE = object()

        def _stream_headers(self, marker: StreamResponse, *, head_only: bool) -> Headers:
            headers = Headers(marker.headers)
            if marker.media_type and "content-type" not in headers:
                headers.set("Content-Type", marker.media_type)
            if not head_only:
                headers.set("Transfer-Encoding", "chunked")
            return headers

        def _close_source(self, source) -> None:
            """Best-effort close of a stream source after a disconnect/error.

            Sync generators/file-likes close inline; an async generator
            must be closed on the loop that owns it, so it is handed back
            via ``_close_asyncgen`` (called from inside ``asyncio.run``).
            """
            aclose = getattr(source, "aclose", None)
            if callable(aclose) and inspect.isasyncgen(source):
                return  # closed by the async producer; see _drive_async_stream
            close = getattr(source, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

        async def _close_asyncgen(self, agen) -> None:
            # Runs inside the stream's own event loop (handler thread).
            try:
                await agen.aclose()
            except Exception:
                pass

        def _encode_chunk(self, chunk) -> bytes:
            if isinstance(chunk, str):
                return chunk.encode("utf-8")
            if isinstance(chunk, (bytearray, memoryview)):
                return bytes(chunk)
            return chunk

        def _write_frame(self, wsock, data: bytes) -> bool:
            """Write one chunked frame; False on disconnect (already logged)."""
            try:
                wsock.write(b"%x\r\n" % len(data))
                wsock.write(data)
                wsock.write(b"\r\n")
                wsock.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                logger.debug("Client disconnected mid-stream; ending stream")
                return False
            except OSError:
                logger.debug("Socket error mid-stream; ending stream")
                return False
            return True

        def _end_stream(self, wsock) -> None:
            try:
                wsock.write(b"0\r\n\r\n")
                wsock.flush()
            except Exception:
                pass

        def _drive_async_stream(self, marker: StreamResponse, wsock) -> None:
            """Drive an async-generator source on a private loop thread.

            The handler thread never runs a loop itself: a daemon thread
            owns ``asyncio.run`` and its producer coroutine, relaying
            chunks through a queue; this thread peeks the first item
            (so a pre-yield ``HttpError`` becomes its status before any
            header is committed), commits the chunked headers, then
            writes frames with a flush each. On disconnect it sets a
            stop event and *joins* the producer thread — the producer
            cancels its current ``__anext__``, awaits ``aclose()``
            (running the generator's ``finally``) on its own loop, and
            signals completion, so the handler thread finishes promptly
            instead of leaking a live generator. A post-yield
            ``HttpError`` ends the stream silently (status committed).
            """
            agen = marker.gen
            out: queue.Queue = queue.Queue()
            stop = threading.Event()
            done = threading.Event()
            loop_ref: list[Optional[asyncio.AbstractEventLoop]] = [None]
            async_stop_ref: list[Optional[asyncio.Event]] = [None]

            def _signal_stop() -> None:
                stop.set()
                lp, ev = loop_ref[0], async_stop_ref[0]
                if lp is not None and ev is not None:
                    try:
                        lp.call_soon_threadsafe(ev.set)
                    except RuntimeError:
                        pass

            async def produce() -> None:
                current = None
                async_stop = asyncio.Event()
                if stop.is_set():
                    async_stop.set()
                async_stop_ref[0] = async_stop
                loop_ref[0] = asyncio.get_running_loop()
                try:
                    current = agen.__aiter__().__anext__()
                    while not stop.is_set():
                        try:
                            # Wait for either the next chunk or an event-driven
                            # stop signal from the writer thread (0% idle CPU).
                            task = asyncio.ensure_future(current)
                            stop_task = asyncio.ensure_future(async_stop.wait())
                            try:
                                finished, _pending = await asyncio.wait(
                                    {task, stop_task}, return_when=asyncio.FIRST_COMPLETED
                                )
                            except asyncio.CancelledError:
                                task.cancel()
                                raise
                            if stop_task in finished and task not in finished:
                                task.cancel()
                                try:
                                    await task
                                except BaseException:
                                    pass
                                break
                            stop_task.cancel()
                            chunk = task.result()  # raises the gen's error, if any
                            out.put(("chunk", chunk))
                            current = agen.__aiter__().__anext__()
                        except StopAsyncIteration:
                            break
                except BaseException as exc:  # noqa: BLE001 - relayed to the writer
                    if not stop.is_set():
                        out.put(("error", exc))
                finally:
                    try:
                        await agen.aclose()
                    except Exception:
                        pass
                    done.set()
                    out.put(("done", None))

            def runner() -> None:
                try:
                    asyncio.run(produce())
                except BaseException:  # noqa: BLE001 - produce() already relayed
                    pass
                finally:
                    done.set()
                    out.put(("done", None))

            thread = threading.Thread(target=runner, daemon=True)
            thread.start()

            # Peek the first item WITHOUT committing headers: a pre-yield
            # HttpError must become its status, not a committed 200.
            kind, payload = out.get()
            if kind == "error":
                if isinstance(payload, HttpError):
                    self._write_response(
                        json_response(
                            {"detail": payload.detail},
                            status=payload.status_code,
                            headers=payload.headers,
                        ),
                        head_only=False,
                    )
                else:
                    logger.exception("Unhandled error in stream source")
                    try:
                        self._write_response(
                            json_response({"detail": "Internal Server Error"}, status=500),
                            head_only=False,
                        )
                    except Exception:
                        pass
                _signal_stop()
                done.wait(timeout=5)
                thread.join(timeout=5)
                return
            if kind == "done":  # empty stream: commit headers + terminator
                self._send_stream_headers(marker)
                self._end_stream(wsock)
                thread.join(timeout=5)
                return

            # First chunk in hand: commit headers, write it, then relay.
            self._send_stream_headers(marker)
            pending = payload
            while True:
                if pending is not None:
                    data = self._encode_chunk(pending)
                    if data and not self._write_frame(wsock, data):
                        _signal_stop()
                        done.wait(timeout=5)
                        thread.join(timeout=5)
                        return
                kind, payload = out.get()
                if kind == "chunk":
                    pending = payload
                    continue
                if kind == "error":
                    if isinstance(payload, HttpError):
                        logger.warning(
                            "Stream raised HttpError after first chunk (post-yield); "
                            "ending stream silently: %s",
                            payload,
                        )
                    else:
                        logger.exception("Unhandled error in stream source")
                    self._end_stream(wsock)
                    thread.join(timeout=5)
                    return
                # done
                self._end_stream(wsock)
                thread.join(timeout=5)
                return

        def _send_stream_headers(self, marker: StreamResponse) -> None:
            headers = self._stream_headers(marker, head_only=False)
            self.send_response(marker.status, _reason_phrase(marker.status) or None)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()

        def _write_stream(self, marker: StreamResponse, *, head_only: bool) -> None:
            """Stream a marker's chunks to ``wfile`` (chunked, flushed)."""
            wsock = self.wfile
            source = marker.gen
            is_async = inspect.isasyncgen(source)
            try:
                if head_only:
                    # HEAD: commit headers, never write chunks (RFC 9110).
                    # The source is closed without being driven.
                    if is_async:
                        asyncio.run(self._close_asyncgen(source))
                    else:
                        self._close_source(source)
                    headers = self._stream_headers(marker, head_only=True)
                    self.send_response(marker.status, _reason_phrase(marker.status) or None)
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.end_headers()
                    return

                if is_async:
                    self._drive_async_stream(marker, wsock)
                    return

                # Sync sources: peek the first chunk so an HttpError raised
                # before the first yield becomes its status, not a 200.
                chunks = iter_chunks(source)
                try:
                    first = next(chunks, None)
                except HttpError as err:
                    self._write_response(
                        json_response(
                            {"detail": err.detail}, status=err.status_code, headers=err.headers
                        ),
                        head_only=False,
                    )
                    return
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    logger.debug("Client disconnected before first stream chunk")
                    return

                self._send_stream_headers(marker)

                pending = first
                while True:
                    if pending is not None:
                        if not self._write_frame(wsock, pending):
                            self._close_source(source)
                            return
                    try:
                        pending = next(chunks, None)
                    except HttpError as err:
                        logger.warning(
                            "Stream raised HttpError after first chunk (post-yield); "
                            "ending stream silently: %s",
                            err,
                        )
                        break
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        logger.debug("Client disconnected mid-stream; ending stream")
                        return
                    if pending is None:
                        break
                self._end_stream(wsock)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                logger.debug("Client disconnected mid-stream; ending stream")
            except Exception:
                logger.exception("Unhandled error serving stream")

        def _write_result(self, response, *, head_only: bool) -> None:
            """Route a dispatch result to its writer (Task 4 seam)."""
            if isinstance(response, StreamResponse):
                self._write_stream(response, head_only=head_only)
                return
            self._write_response(response, head_only=head_only)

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
