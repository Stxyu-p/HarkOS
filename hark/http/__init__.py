"""Stdlib HTTP core (zero-dependency replacement for FastAPI/Starlette).

Task 1 surface: ``Request``, ``Response``, ``HttpError``, ``json_response``
plus the case-insensitive ``Headers`` mapping. ``Router``/``stream_response``
land in Tasks 2/3-4 and are exported here when they exist.
"""

from __future__ import annotations

from .headers import Headers
from .request import Request
from .response import HttpError, Response, json_response

__all__ = [
    "Headers",
    "HttpError",
    "Request",
    "Response",
    "json_response",
]
