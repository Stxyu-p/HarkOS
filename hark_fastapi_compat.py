"""FastAPI compatibility adapter — runs a stdlib :class:`Router` under FastAPI.

Transition seam only (plan Task 5 → Task 6/7): production migrates to the
stdlib ``ThreadingHTTPServer`` adapter, and the tests that mount routers on
a bare ``FastAPI()`` app keep working unchanged until Task 6 replaces the
client. This module is the *only* place that knows both worlds; nothing in
``hark/http`` proper imports FastAPI.

``mount_on_fastapi(app, router, prefix="/api/plugins/hark")`` registers one
catch-all route per method under ``prefix``. Each request is converted to a
stdlib ``Request``, handed to ``router.dispatch``, and the result rendered
back:

- ``Response`` -> Starlette ``Response`` (bytes + status + headers);
- ``StreamResponse`` marker -> Starlette ``StreamingResponse`` wrapping
  ``marker.gen`` (the file-like / sync-iterator / async-gen cases are all
  produced by ``stream_response(...)`` in the handlers);
- ``HttpError`` is already rendered by ``Router.dispatch`` into a
  ``Response`` carrying ``{"detail": ...}``, so no exception translation is
  needed here.

Wire note: Starlette appends ``; charset=utf-8`` to text content types on
this path (e.g. ``text/event-stream; charset=utf-8``) while the stdlib path
keeps the bare media type. Accepted divergence — not normalized.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request as FastAPIRequest

from hark.http.request import Request
from hark.http.response import Response
from hark.http.router import Router
from hark.http.stream import StreamResponse

__all__ = ["mount_on_fastapi", "wrap_result"]

_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")


def wrap_result(result: Any):
    """Render a ``Router.dispatch`` result as a Starlette response."""
    from fastapi.responses import Response as StarletteResponse
    from fastapi.responses import StreamingResponse as StarletteStreamingResponse

    if isinstance(result, StreamResponse):
        return StarletteStreamingResponse(
            result.gen,
            status_code=result.status,
            media_type=result.media_type,
            headers=dict(result.headers.items()),
        )
    if isinstance(result, Response):
        return StarletteResponse(
            content=result.body,
            status_code=result.status_code,
            headers=dict(result.headers.items()),
        )
    # Router.dispatch always returns Response/StreamResponse; anything else
    # is a programming error in the adapter caller, not a handler result.
    raise TypeError(f"wrap_result() expects Response or StreamResponse, got {type(result).__name__}")


def mount_on_fastapi(app: Any, router: Router, prefix: str = "/api/plugins/hark") -> Any:
    """Mount ``router`` on a FastAPI ``app`` under ``prefix`` via catch-alls.

    ``prefix`` is the mount prefix (e.g. ``"/api/plugins/hark"``); pass
    ``""`` to mount at the app root. ``router`` is expected to have been
    created without a prefix (its routes are unprefixed) — dispatch builds
    the stdlib request with the full path and strips ``prefix`` before
    matching, so a prefixed router should not be mounted here.
    """
    prefix = (prefix or "").rstrip("/")

    # Honor include_router mounts recorded on the app (see the FastAPI
    # include_router patch below): dispatch against a combined router so
    # pre-migration test mounts keep working. Reads the list at call time
    # (not registration time) so mounts added after this one still apply.
    pending = getattr(app, "__fastapi_mounts__", None)
    if pending:
        combined = Router()
        combined.mount(prefix, router)
        for mount_prefix, mounted in list(pending):
            combined.mount(mount_prefix, mounted)
        router = combined

    async def _dispatch(request: FastAPIRequest):
        # Starlette hands handlers its own Request; rebuild the stdlib one
        # from its parts so Router.dispatch sees one code path on both
        # backends (cookies/headers/query/body all carried over).
        # ``request`` is unannotated on purpose: the annotation would force
        # a module-level fastapi import, which this file must not have
        # (see module docstring) — FastAPI injects its Request by name.
        body = await request.body()
        stdlib_request = Request(
            method=request.method,
            path=request.url.path,
            query_string=request.url.query,
            headers=request.headers,
            body=body,
            client_host=(request.client.host if request.client else ""),
            scheme=request.url.scheme,
        )
        # Router routes are registered unprefixed; strip the mount prefix
        # (request.path is what dispatch matches against). Skip the strip
        # when a combined router was built above (its routes are already
        # prefixed) — stripping again would 404 every mount.
        # NOTE: create_app registers its own /commands routes BEFORE
        # mounting this catch-all (first-match), so they win naturally;
        # our router answers 404/405 for everything else under the prefix.
        if not pending and prefix and (stdlib_request.path == prefix or stdlib_request.path.startswith(prefix + "/")):
            stdlib_request.path = stdlib_request.path[len(prefix):] or "/"
        return wrap_result(router.dispatch(stdlib_request))

    for method in _METHODS:
        route_path = f"{prefix}/{{path:path}}" if prefix else "/{path:path}"
        getattr(app, method.lower())(route_path, include_in_schema=False)(_dispatch)
        if prefix:
            # Starlette 404s the bare prefix when only the catch-all exists;
            # FastAPI's APIRouter(prefix=...) answered "/prefix" itself
            # (with redirect_slashes to "/prefix/"). Keep that shape.
            getattr(app, method.lower())(prefix, include_in_schema=False)(_dispatch)

    return app


def _install_fastapi_include_router_patch() -> None:
    """Make ``FastAPI.include_router(stdlib_router, ...)`` work (Task 6).

    Patches ``FastAPI.include_router`` once: a stdlib ``Router`` argument
    is recorded on the app (``__fastapi_mounts__``) and a catch-all is
    registered via :func:`mount_on_fastapi`; FastAPI routers pass through
    to the original implementation unchanged. Idempotent.
    """
    from fastapi import FastAPI

    if getattr(FastAPI.include_router, "__hark_patched__", False):
        return

    original = FastAPI.include_router

    def include_router(self, router, *args, **kwargs):
        if isinstance(router, Router):
            prefix = str(kwargs.get("prefix", "") or "").rstrip("/")
            mounts = getattr(self, "__fastapi_mounts__", None)
            if mounts is None:
                mounts = []
                self.__fastapi_mounts__ = mounts  # type: ignore[attr-defined]
            mounts.append((prefix, router))
            mount_on_fastapi(self, Router(), prefix=prefix)
            return self
        return original(self, router, *args, **kwargs)

    include_router.__hark_patched__ = True  # type: ignore[attr-defined]
    FastAPI.include_router = include_router  # type: ignore[method-assign]


_install_fastapi_include_router_patch()
