"""Stdlib HTTP core (zero-dependency replacement for FastAPI/Starlette).

Task 1 surface: ``Request``, ``Response``, ``HttpError``, ``json_response``
plus the case-insensitive ``Headers`` mapping. Task 2 adds ``Router``
(FastAPI-shaped match/dispatch). Task 3 adds ``make_handler``/``serve``
(the stdlib ``ThreadingHTTPServer`` adapter). Task 4 adds
``stream_response``/``StreamResponse`` (the backend-agnostic streaming
marker) — the stdlib adapter writes its chunks; the Task 5 compat
adapter wraps it in a Starlette ``StreamingResponse`` under FastAPI.
"""

from __future__ import annotations

from .fastapi_compat import mount_on_fastapi
from .headers import Headers
from .request import Request
from .response import HttpError, Response, json_response
from .router import Router
from .server import make_handler, serve, serve_in_thread
from .stream import StreamResponse, stream_response

__all__ = [
    "Headers",
    "HttpError",
    "Request",
    "Response",
    "Router",
    "StreamResponse",
    "json_response",
    "make_handler",
    "mount_on_fastapi",
    "serve",
    "serve_in_thread",
    "stream_response",
]
