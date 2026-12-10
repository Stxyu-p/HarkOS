"""Stdlib HTTP core (zero-dependency replacement for FastAPI/Starlette).

Task 1 surface: ``Request``, ``Response``, ``HttpError``, ``json_response``
plus the case-insensitive ``Headers`` mapping. Task 2 adds ``Router``
(FastAPI-shaped match/dispatch). ``stream_response`` lands in Tasks 3-4
and is exported here when it exists.
"""

from __future__ import annotations

from .headers import Headers
from .request import Request
from .response import HttpError, Response, json_response
from .router import Router

__all__ = [
    "Headers",
    "HttpError",
    "Request",
    "Response",
    "Router",
    "json_response",
]
