"""Stdlib HTTP core (zero-dependency replacement for FastAPI/Starlette).

Task 1 surface: ``Request``, ``Response``, ``HttpError``, ``json_response``
plus the case-insensitive ``Headers`` mapping. Task 2 adds ``Router``
(FastAPI-shaped match/dispatch). Task 3 adds ``make_handler``/``serve``
(the stdlib ``ThreadingHTTPServer`` adapter). ``stream_response`` lands in
Task 4 and is exported here when it exists.
"""

from __future__ import annotations

from .headers import Headers
from .request import Request
from .response import HttpError, Response, json_response
from .router import Router
from .server import make_handler, serve, serve_in_thread

__all__ = [
    "Headers",
    "HttpError",
    "Request",
    "Response",
    "Router",
    "json_response",
    "make_handler",
    "serve",
    "serve_in_thread",
]
