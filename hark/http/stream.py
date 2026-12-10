"""Backend-agnostic streaming marker — the Task 4 seam.

``stream_response(gen, media_type, headers)`` returns a :class:`StreamResponse`
carrying the chunk source plus framing, with **no** FastAPI/Starlette import
anywhere. Each backend owns the wire:

- the stdlib server adapter (:mod:`hark.http.server`) writes the chunks
  itself (driving async generators on its own event loop);
- the Task 5 FastAPI compat adapter wraps the marker in a
  ``StreamingResponse`` when a handler runs under FastAPI.

The marker carries no status code: streaming always commits ``200`` unless
the source raises :class:`~hark.http.response.HttpError` *before* its first
chunk, in which case the adapter/helper substitutes the error's status
before any header is sent. An ``HttpError`` after the first chunk cannot
change the status — the adapter ends the stream silently and logs a
warning.

Chunk sources accepted (``gen``):

- an async generator (the SSE ``_gen()`` shape: ``async for chunk in gen``);
- a synchronous iterator/generator of ``str``/``bytes``;
- a file-like object with ``.read()`` (the ZIP ``io.BytesIO`` shape) —
  read in fixed-size blocks so a large payload is never buffered whole;
- plain ``bytes``/``str`` (a single chunk).

``str`` chunks are UTF-8 encoded by the writer; ``headers`` may be a dict,
pair iterable, or ``Headers`` and is normalized to :class:`Headers`.
"""

from __future__ import annotations

from .headers import Headers

__all__ = ["StreamResponse", "stream_response"]

# Read size for file-like sources (ZIP payloads can be megabytes; 64 KiB
# blocks keep memory flat and socket writes reasonably sized).
_CHUNK_SIZE = 65536


class StreamResponse:
    """Marker carrying a chunk source + framing for a backend adapter."""

    __slots__ = ("gen", "media_type", "headers", "status")

    def __init__(self, gen, media_type: str | None = None, headers=None, status: int = 200):
        self.gen = gen
        self.media_type = media_type
        self.headers = Headers(headers)
        self.status = int(status)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"StreamResponse(media_type={self.media_type!r}, "
            f"gen={type(self.gen).__name__})"
        )


def stream_response(gen, media_type: str | None = None, headers=None) -> StreamResponse:
    """Build the backend-agnostic streaming marker (see module docstring)."""
    return StreamResponse(gen, media_type=media_type, headers=headers)


def iter_chunks(source):
    """Yield ``bytes`` chunks from a sync source (iterator / file-like / bytes).

    File-like objects are read in ``_CHUNK_SIZE`` blocks; ``read(n)`` may
    return ``b""`` transiently on some streams, so only ``None``/empty-at-EOF
    ends iteration — an empty read is skipped, never yielded as a frame.
    Async generators are NOT handled here; the server adapter drives those
    on its event loop before falling back to this helper.
    """
    if isinstance(source, (bytes, bytearray, memoryview)):
        data = bytes(source)
        if data:
            yield data
        return
    if isinstance(source, str):
        if source:
            yield source.encode("utf-8")
        return
    read = getattr(source, "read", None)
    if callable(read):
        while True:
            block = read(_CHUNK_SIZE)
            if not block:
                break
            if isinstance(block, str):
                block = block.encode("utf-8")
            yield bytes(block)
        return
    for chunk in source:
        if chunk is None:
            continue
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        elif isinstance(chunk, (bytearray, memoryview)):
            chunk = bytes(chunk)
        if chunk:
            yield chunk
