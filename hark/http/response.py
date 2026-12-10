"""Stdlib ``Response`` + ``HttpError`` — replacements for the Starlette
types the handlers use today (``JSONResponse``/``Response``/``HTTPException``).

``Response`` carries already-serialized ``body`` bytes plus a
case-insensitive ``headers`` mapping; serialization happens here so the
server adapter (Task 3) only has to write bytes to the socket.

``HttpError`` mirrors ``HTTPException(status_code=..., detail=...)`` with
positional args. The Router (Task 2) catches it and renders
``{"detail": detail}`` with its status code.
"""

from __future__ import annotations

import json

from .headers import Headers

_JSON_MEDIA_TYPE = "application/json"


def _serialize_body(body, media_type: str | None) -> tuple[bytes, str | None]:
    """Return (body_bytes, media_type_to_use).

    dict/list (and any non-str/bytes object) serialize to JSON like a
    handler returning a bare dict under FastAPI; bytes pass through;
    str is UTF-8 encoded.
    """
    if body is None:
        return b"", media_type
    if isinstance(body, bytes):
        return body, media_type
    if isinstance(body, (bytearray, memoryview)):
        return bytes(body), media_type
    if isinstance(body, str):
        return body.encode("utf-8"), media_type
    return json.dumps(body, ensure_ascii=False).encode("utf-8"), (media_type or _JSON_MEDIA_TYPE)


class Response:
    """An HTTP response ready to write to a stdlib socket."""

    __slots__ = ("status_code", "body", "headers")

    def __init__(
        self,
        body=b"",
        status: int = 200,
        media_type: str | None = None,
        headers=None,
    ):
        self.status_code = int(status)
        raw, effective_media_type = _serialize_body(body, media_type)
        self.body = raw
        merged = Headers(headers)
        # An explicit Content-Type header always wins over media_type;
        # media_type beats the implicit JSON default for dict bodies.
        if "content-type" not in merged and effective_media_type:
            merged = Headers([*merged.items(), ("Content-Type", effective_media_type)])
        self.headers = merged

    @property
    def status(self) -> int:
        return self.status_code

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Response(status_code={self.status_code}, body={len(self.body)} bytes)"


def json_response(data, status: int = 200, headers=None) -> Response:
    """JSON response with ``Content-Type: application/json``."""
    return Response(data, status=status, media_type=_JSON_MEDIA_TYPE, headers=headers)


class HttpError(Exception):
    """HTTP error raised by handlers; rendered by the Router as
    ``{"detail": detail}`` with ``status_code``."""

    def __init__(self, status_code: int, detail: str = "", headers=None):
        self.status_code = int(status_code)
        self.detail = detail
        self.headers = Headers(headers)
        super().__init__(f"{self.status_code}: {detail}" if detail else str(self.status_code))
