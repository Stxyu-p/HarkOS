"""Stdlib ``Router`` — FastAPI-shaped routing + dispatch, zero dependencies.

This is the piece that lets the existing ``hark_api.py`` handlers move over
with only the decorator/import lines changing::

    router = Router()
    # or, mounted by the server adapter under a prefix:
    router = Router(prefix="/api/plugins/hark")

    @router.get("/persona/{name}")
    async def get_persona(name: str): ...

    @router.post("/session")
    async def create_session(body: dict): ...

    @router.get("/js/{file_path:path}")   # multi-segment, like Starlette
    async def standalone_js(file_path: str): ...

Prefix / mount API (the one pinned API for this project):

- ``Router(prefix="/x")`` — every route registered on that router lives
  under ``/x``. ``match()`` and ``dispatch()`` expect the full prefixed
  path.
- ``parent.mount("/x", child)`` — copies the child's routes into the
  parent under ``self.prefix + "/x"``, at call time. The child keeps its
  own (unmounted) routes and stays dispatchable on its own. Mounting at
  ``""`` (or ``"/"``) mounts at the parent's root. Returns ``self`` so
  calls can chain.

Matching semantics:

- ``{name}`` matches exactly one path segment (anything but ``/``) and
  the captured value is URL-decoded.
- ``{name:path}`` (Starlette's ``path`` converter) matches the rest of
  the path greedily, slashes included, URL-decoded. Unknown converters
  are rejected with ``ValueError`` at registration time.
- Routes are tried in registration order; the first full match wins.
- ``HEAD`` falls back to a ``GET`` route when no explicit ``HEAD`` route
  exists (Starlette parity — the server adapter strips the body).

Dispatch semantics (``dispatch(request) -> Response``), driven by
``inspect.signature(handler)``:

- A parameter whose name matches a ``{param}`` in the path pattern gets
  the captured (decoded) value, coerced by its annotation like a query
  parameter.
- A parameter named ``request`` — or annotated as this package's
  ``Request`` — gets the request object itself.
- A parameter named ``body`` gets the parsed JSON body (rules below).
- Every other parameter is a query parameter: value from
  ``request.query``, coerced by annotation; unknown extra query
  parameters are ignored (FastAPI default); a missing parameter with a
  signature default uses the default; a missing required parameter is a
  400. ``*args``/``**kwargs`` receive nothing.

Query/path coercion by annotation: ``int`` via ``int()`` (negatives
allowed), ``float`` via ``float()``, ``bool`` accepts only
``true``/``false``/``1``/``0`` case-insensitively, ``str`` (and no
annotation, ``Any``, or any other annotation) passes the raw string
through. ``Optional[X]`` / ``X | None`` unwraps to ``X``. Any coercion
failure is a 400 ``{"detail": ...}``, never a 500.

Body rules (plan Review Focus #2 — pinned by ``tests/test_http_core.py``):

- The body is parsed with ``Request.body_json()``: empty/whitespace body
  is the ``None`` sentinel; malformed/undecodable JSON is a 400 for
  every body shape, including optional ones.
- Dict-annotated bodies (``body: dict``, ``body: dict[str, Any]``, and
  their ``Optional[...]`` forms) never receive ``None``/list/scalar
  silently:
  - empty body + required ``dict`` -> handler gets ``{}`` (the
    existing handlers all guard with ``body or {}``; this is the parity
    the plan pinned — a required-dict 400 would be the alternative);
  - empty body + ``Optional[dict]`` -> handler gets ``None``;
  - a JSON object -> the dict;
  - any other JSON value (array, string, number, bool, explicit
    ``null``) -> 400 ``{"detail": "Request body must be a JSON object"}``.
- Non-dict annotations (unannotated, ``Any``, ``list``, ...) receive the
  parsed JSON as-is; an empty body gives ``None``.

Handler invocation: handlers are awaited via ``asyncio.run`` per request
(the server runs ``dispatch`` in a ``ThreadingHTTPServer`` thread pool,
so no event loop is ever shared across threads; ``dispatch`` must be
called from a thread without a running loop). A plain synchronous
handler is called directly; if a synchronous callable returns a
coroutine it is awaited the same way. Async-generator handlers are not
supported — streaming handlers return a ``StreamResponse`` marker via
``stream_response(...)`` (Task 4), which dispatch passes through
untouched; the server adapter drives the chunk source.

``Response`` passes through untouched; ``StreamResponse`` (Task 4's
streaming marker) passes through untouched too — the server adapter owns
the wire for it. ``dict`` / ``list`` become JSON 200; ``None`` becomes an
empty 200; ``HttpError``
becomes ``{"detail": detail}`` with its status (headers preserved); any
other exception is logged with a traceback server-side and answered
``500 {"detail": "Internal Server Error"}`` — tracebacks never reach the
client. No matching path -> 404; path matches only under other methods
-> 405 with an ``Allow`` header.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import types
from typing import Any, Union, get_args, get_origin, get_type_hints
from urllib.parse import unquote

from .request import Request
from .response import HttpError, Response, json_response
from .stream import StreamResponse

logger = logging.getLogger(__name__)

_NONE_TYPE = type(None)
_UNION_TYPES = (Union, types.UnionType) if hasattr(types, "UnionType") else (Union,)

_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::([A-Za-z_][A-Za-z0-9_]*))?\}")
_KNOWN_CONVERTERS = {None, "path"}

_NAME_TO_TYPE = {"str": str, "int": int, "float": float, "bool": bool, "dict": dict, "list": list}

_TRUE_VALUES = {"true", "1"}
_FALSE_VALUES = {"false", "0"}


def _normalize_prefix(prefix: str) -> str:
    """``""``/``"/"`` -> ``""``; ``"api"`` -> ``"/api"``; ``"/api/"`` -> ``"/api"``."""
    cleaned = str(prefix or "").strip()
    if cleaned in ("", "/"):
        return ""
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    return cleaned.rstrip("/") or ""


def _normalize_path(path: str) -> str:
    cleaned = str(path or "/")
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    return cleaned


class _Rule:
    """One registered route: ``(method, full_path, handler)`` + compiled pattern."""

    __slots__ = ("method", "path", "handler", "_pattern", "prefix")

    def __init__(self, method: str, path: str, handler, prefix: str = ""):
        self.method = method
        self.path = path
        self.handler = handler
        self.prefix = prefix
        self._pattern = self._compile(path)

    @staticmethod
    def _compile(path: str) -> re.Pattern:
        parts: list[str] = []
        pos = 0
        seen: set[str] = set()
        for match in _PARAM_RE.finditer(path):
            name, converter = match.group(1), match.group(2)
            if converter not in _KNOWN_CONVERTERS:
                raise ValueError(
                    f"Unsupported path converter {converter!r} in {path!r}; "
                    "only {name} and {name:path} are supported"
                )
            if name in seen:
                raise ValueError(f"Duplicate path parameter {name!r} in {path!r}")
            seen.add(name)
            parts.append(re.escape(path[pos : match.start()]))
            if converter == "path":
                parts.append(f"(?P<{name}>.+)")
            else:
                parts.append(f"(?P<{name}>[^/]+)")
            pos = match.end()
        parts.append(re.escape(path[pos:]))
        return re.compile(r"\A" + "".join(parts) + r"\Z")

    def match_path(self, path: str):
        """Return URL-decoded params if ``path`` matches, else ``None``."""
        matched = self._pattern.match(path)
        if matched is None:
            return None
        return {name: unquote(value) for name, value in matched.groupdict().items()}

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Route({self.method} {self.path!r} -> {getattr(self.handler, '__name__', self.handler)!r})"


# ---------------------------------------------------------------------------
# Annotation helpers


def _type_from_name(text: str):
    """Best-effort type for a string annotation fragment (``dict[str, Any]`` -> dict)."""
    text = text.strip()
    base = text.split("[", 1)[0].strip()
    return _NAME_TO_TYPE.get(base)


def _unwrap_optional(annotation):
    """Return ``(inner, is_optional)`` for ``Optional[X]`` / ``X | None`` annotations."""
    if annotation is None or annotation is inspect.Signature.empty:
        return annotation, False
    if isinstance(annotation, str):
        text = annotation.strip()
        for prefix in ("Optional[", "typing.Optional["):
            if text.startswith(prefix) and text.endswith("]"):
                return _type_from_name(text[len(prefix) : -1]) or text[len(prefix) : -1], True
        if "|" in text:
            sides = [side.strip() for side in text.split("|")]
            non_none = [side for side in sides if side != "None"]
            if len(sides) == 2 and len(non_none) == 1:
                return _type_from_name(non_none[0]) or non_none[0], True
        return _type_from_name(text) or annotation, False
    origin = get_origin(annotation)
    if origin in _UNION_TYPES or isinstance(annotation, types.UnionType):
        args = get_args(annotation)
        non_none = [arg for arg in args if arg is not _NONE_TYPE]
        if len(non_none) < len(args):
            if len(non_none) == 1:
                return non_none[0], True
            return annotation, True
    return annotation, False


def _is_dict_annotation(annotation) -> bool:
    inner, _ = _unwrap_optional(annotation)
    if inner is dict:
        return True
    return get_origin(inner) is dict


def _coerce_scalar(raw: str, annotation, *, kind: str, name: str):
    """Coerce a raw query/path string by annotation; failures are 400s."""
    inner, _ = _unwrap_optional(annotation)
    if isinstance(inner, str):
        inner = _type_from_name(inner) or str
    if inner is str or inner is Any or inner is inspect.Signature.empty or inner is None:
        return raw
    label = f"{kind} parameter '{name}'"
    if inner is bool:
        lowered = raw.lower()
        if lowered in _TRUE_VALUES:
            return True
        if lowered in _FALSE_VALUES:
            return False
        raise HttpError(400, f"Invalid {label}: expected a boolean (true/false/1/0), got {raw!r}")
    if inner is int:
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise HttpError(400, f"Invalid {label}: expected an integer, got {raw!r}") from None
    if inner is float:
        try:
            return float(raw)
        except (TypeError, ValueError):
            raise HttpError(400, f"Invalid {label}: expected a number, got {raw!r}") from None
    # Any other annotation (list, custom, ...): pass the raw string through.
    return raw


def _resolved_hints(handler) -> dict:
    try:
        return dict(get_type_hints(handler))
    except Exception:  # unresolvable names: fall back to raw annotations
        return {}


def _coerce_body(request: Request, annotation, *, is_optional_default: bool):
    """Apply the pinned body rules (see module docstring) for one ``body`` param."""
    try:
        parsed = request.body_json()
    except ValueError:
        raise HttpError(400, "Request body is not valid JSON") from None

    dict_ann = _is_dict_annotation(annotation)
    _, optional_ann = _unwrap_optional(annotation)
    optional = optional_ann or is_optional_default
    body_is_empty = not request.body or not request.body.strip()

    if dict_ann:
        if body_is_empty:
            return None if optional else {}
        if isinstance(parsed, dict):
            return parsed
        raise HttpError(400, "Request body must be a JSON object")
    # Non-dict annotations receive the parsed value as-is; empty body -> None.
    return None if body_is_empty else parsed


# ---------------------------------------------------------------------------
# Router


class Router:
    """Method+path router with FastAPI-shaped dispatch. See module docstring."""

    __slots__ = ("prefix", "_routes")

    def __init__(self, prefix: str = ""):
        self.prefix = _normalize_prefix(prefix)
        self._routes: list[_Rule] = []

    # -- registration ---------------------------------------------------------

    def _full_path(self, path: str) -> str:
        return self.prefix + _normalize_path(path)

    def route(self, method: str, path: str, **_ignored):
        """Register ``handler`` for ``method path``. Extra FastAPI-style kwargs
        (``response_class=``, ``include_in_schema=``, ...) are accepted and
        ignored so migrated decorators keep working unchanged."""
        method = str(method).upper()

        def decorator(handler):
            self._routes.append(_Rule(method, self._full_path(path), handler))
            return handler

        return decorator

    def get(self, path: str, **kwargs):
        return self.route("GET", path, **kwargs)

    def post(self, path: str, **kwargs):
        return self.route("POST", path, **kwargs)

    def put(self, path: str, **kwargs):
        return self.route("PUT", path, **kwargs)

    def patch(self, path: str, **kwargs):
        return self.route("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs):
        return self.route("DELETE", path, **kwargs)

    def head(self, path: str, **kwargs):
        return self.route("HEAD", path, **kwargs)

    def mount(self, prefix: str, other: "Router") -> "Router":
        """Copy ``other``'s routes into this router under ``self.prefix + prefix``.

        Copies are taken at call time (later registrations on the child do
        not appear here); the child itself is untouched. Returns ``self``.
        """
        if not isinstance(other, Router):
            raise TypeError(f"mount() expects a Router, got {type(other).__name__}")
        base = self.prefix + _normalize_prefix(prefix)
        for rule in other._routes:
            self._routes.append(_Rule(rule.method, base + rule.path, rule.handler, prefix=base))
        return self

    def include_router(self, other: "Router", prefix: str = "") -> "Router":
        """FastAPI-shaped alias of :meth:C:/Users/gugmn/AppData/Local/Temp on /tmp type ntfs (binary,noacl,posix=0,usertemp)
C:/Program Files/WindowsApps/NousResearchInc.HermesAgent_2026.8192.2543.0_x64__sznbd6dv1j3v4/app/resources/agent-payload/tools/git-2.56.1+1-win32-x64 on / type ntfs (binary,noacl,auto)
C:/Program Files/WindowsApps/NousResearchInc.HermesAgent_2026.8192.2543.0_x64__sznbd6dv1j3v4/app/resources/agent-payload/tools/git-2.56.1+1-win32-x64/usr/bin on /bin type ntfs (binary,noacl,auto)
C: on /c type ntfs (binary,noacl,posix=0,user,noumount,auto) (Task 5 compat).

        app.include_router(router, prefix=...) is the call shape the
        host tests use against a bare FastAPI app; accepting the same
        shape here lets them mount the stdlib Router unchanged. Copies
        other's routes into this router under self.prefix + prefix
        at call time, exactly like mount. Returns self.
        """
        return self.mount(prefix, other)

    @property
    def routes(self) -> list:
        """Registered routes as ``(method, full_path, handler)`` triples."""
        return [(rule.method, rule.path, rule.handler) for rule in self._routes]

    # -- matching ---------------------------------------------------------------

    @staticmethod
    def _clean_path(path: str) -> str:
        cleaned = str(path or "/").split("?", 1)[0]
        return cleaned if cleaned.startswith("/") else "/" + cleaned

    def _find(self, method: str, path: str):
        """First ``(handler, params)`` for method+path, or ``None``.

        ``HEAD`` falls back to ``GET`` routes when no explicit ``HEAD``
        route matches (Starlette parity).
        """
        methods = [method]
        if method == "HEAD":
            methods.append("GET")
        for wanted in methods:
            for rule in self._routes:
                if rule.method != wanted:
                    continue
                params = rule.match_path(path)
                if params is not None:
                    return rule.handler, params
        return None

    def match(self, method: str, path: str):
        """Return ``(handler, params)`` for ``method path``, or ``None``.

        ``params`` values are URL-decoded strings. A query string suffix
        on ``path`` is ignored. ``HEAD`` may return a ``GET`` handler.
        """
        return self._find(str(method).upper(), self._clean_path(path))

    def _allowed_methods(self, path: str) -> list[str]:
        allowed: list[str] = []
        for rule in self._routes:
            if rule.match_path(path) is not None and rule.method not in allowed:
                allowed.append(rule.method)
        if "GET" in allowed and "HEAD" not in allowed:
            allowed.append("HEAD")
        return allowed

    # -- dispatch ---------------------------------------------------------------

    def dispatch(self, request: Request) -> Response:
        """Run the matched handler for ``request`` and render its result.

        Must be called from a thread without a running event loop (the
        stdlib server adapter calls it from its thread pool).
        """
        path = self._clean_path(request.path)
        found = self._find(str(request.method).upper(), path)
        if found is None:
            allowed = self._allowed_methods(path)
            if allowed:
                return json_response(
                    {"detail": "Method Not Allowed"},
                    status=405,
                    headers={"Allow": ", ".join(allowed)},
                )
            return json_response({"detail": "Not Found"}, status=404)

        handler, path_params = found
        try:
            kwargs = self._build_kwargs(handler, request, path_params)
            result = self._call_handler(handler, kwargs)
            return self._render_result(result)
        except HttpError as err:
            return json_response(
                {"detail": err.detail}, status=err.status_code, headers=err.headers
            )
        except Exception:
            logger.exception(
                "Unhandled error in handler %s for %s %s",
                getattr(handler, "__name__", handler),
                request.method,
                path,
            )
            return json_response({"detail": "Internal Server Error"}, status=500)

    def _build_kwargs(self, handler, request: Request, path_params: dict) -> dict:
        try:
            signature = inspect.signature(handler)
        except (TypeError, ValueError):
            return dict(path_params)
        hints = _resolved_hints(handler)
        kwargs: dict[str, Any] = {}
        for name, param in signature.parameters.items():
            if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue
            annotation = hints.get(name, param.annotation)
            if name in path_params:
                kwargs[name] = _coerce_scalar(
                    path_params[name], annotation, kind="path", name=name
                )
            elif name == "request" or annotation is Request:
                kwargs[name] = request
            elif name == "body":
                kwargs[name] = _coerce_body(
                    request,
                    annotation,
                    is_optional_default=param.default is not inspect.Parameter.empty
                    and param.default is None,
                )
            elif name in request.query:
                kwargs[name] = _coerce_scalar(
                    request.query[name], annotation, kind="query", name=name
                )
            elif param.default is not inspect.Parameter.empty:
                kwargs[name] = param.default
            else:
                raise HttpError(400, f"Missing required query parameter '{name}'")
        return kwargs

    @staticmethod
    def _call_handler(handler, kwargs: dict):
        if inspect.iscoroutinefunction(handler):
            return Router._drive(handler(**kwargs))
        result = handler(**kwargs)
        if inspect.iscoroutine(result):
            # A synchronous callable that produced a coroutine: await it the
            # same per-request way instead of leaking it un-awaited.
            return Router._drive(result)
        if inspect.isasyncgen(result):
            Router._drive(result.aclose())
            raise TypeError(
                f"Handler {getattr(handler, '__name__', handler)!r} returned an async "
                "generator; dispatch does not stream — return a Response (Task 4)"
            )
        return result

    @staticmethod
    def _drive(coro):
        """Run ``coro`` to completion from dispatch's synchronous API.

        On the stdlib server path dispatch runs on a worker thread with no
        event loop, so ``asyncio.run`` owns a fresh loop. Under the Task 5
        FastAPI compat adapter dispatch runs inside FastAPI's running loop,
        where ``asyncio.run`` raises -- drive the coroutine in a fresh loop
        on a worker thread instead. Handlers are loop-agnostic (they use
        ``asyncio.to_thread`` + module state), so a fresh loop is correct
        and deadlock-free; the running loop is unaffected.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        # Running loop present (FastAPI compat): fresh loop, worker thread.
        import threading

        result: dict[str, Any] = {}

        def _runner() -> None:
            try:
                result["value"] = asyncio.run(coro)
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                result["error"] = exc

        worker = threading.Thread(target=_runner, daemon=True)
        worker.start()
        worker.join()
        if "error" in result:
            raise result["error"]
        return result.get("value")

    @staticmethod
    def _render_result(result) -> Response:
        if isinstance(result, (Response, StreamResponse)):
            # StreamResponse is the backend-agnostic marker; the server
            # adapter (or the Task 5 compat adapter) owns its wire.
            return result
        if isinstance(result, (dict, list)):
            return json_response(result, status=200)
        if result is None:
            return Response(b"", status=200)
        if isinstance(result, (str, bytes, bytearray, memoryview)):
            return Response(result, status=200)
        # Last resort (FastAPI parity for scalar returns): JSON-serialize.
        return json_response(result, status=200)
