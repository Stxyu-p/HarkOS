"""Stdlib ``Request`` — the FastAPI-shaped request object handlers consume.

Only the members the existing handlers actually use (verified by grep):
``method``, ``path``, ``query``, ``headers``, ``cookies``, ``client``,
``url``, plus ``body_json()`` (Task 2) and ``is_disconnected()`` (Task 4).

Constructor arguments are deliberately fake-friendly so unit tests and the
stdlib server adapter (Task 3) can build requests without a live socket:

- ``method`` defaults to ``"GET"`` and is uppercased.
- ``path`` may carry a ``?query`` suffix; it is split off (unless
  ``query_string``/``query`` is given explicitly).
- ``query``: ``dict[str, str]`` from ``urllib.parse.parse_qs`` — first
  value wins per key, blank values kept (Starlette/FastAPI parity).
- ``headers``: anything ``Headers`` accepts (dict, pair iterable, or an
  ``email.message``-style object with ``.items()``); ``.get`` is
  case-insensitive.
- ``cookies``: parsed from the ``Cookie`` header via
  ``http.cookies.SimpleCookie``; a malformed header yields ``{}`` and
  never raises. An explicit ``cookies`` dict wins over the header.
- ``client``: object with ``.host`` (defaults to an object with
  ``host == ""``, like Starlette's ``client=None`` but never ``None`` so
  ``request.client.host`` is always safe). ``client_host=`` builds one.
- ``url``: object with ``.scheme``. An absolute URL string has its scheme
  parsed; an explicit ``scheme=`` wins; otherwise ``"http"``.
- ``body``: raw bytes (``str`` is UTF-8 encoded).

``body_json()`` semantics (Router decides what "empty" means per route —
see plan Review Focus #2):

- empty / whitespace-only body -> ``None`` sentinel
- anything else parsed as JSON and returned as-is (object, list, scalar);
  shape validation is the Router's job
- invalid JSON or undecodable bytes -> ``ValueError``
  (``json.JSONDecodeError`` and ``UnicodeDecodeError`` are both
  ``ValueError`` subclasses; a UTF-8 BOM is tolerated)
"""

from __future__ import annotations

import json
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

from .headers import Headers


class _ClientAddress:
    """Minimal client address: just ``.host`` (and ``.port`` when known)."""

    __slots__ = ("host", "port")

    def __init__(self, host: str = "", port=None):
        self.host = host
        self.port = port

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"ClientAddress(host={self.host!r}, port={self.port!r})"


class _URL:
    """Minimal URL view: handlers only read ``.scheme`` today."""

    __slots__ = ("scheme", "raw")

    def __init__(self, scheme: str = "http", raw: str = ""):
        self.scheme = scheme
        self.raw = raw

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"URL(scheme={self.scheme!r})"


def _parse_query(query_string: str) -> dict[str, str]:
    """parse_qs -> dict[str, str], first value wins, blanks kept."""
    if not query_string:
        return {}
    parsed = parse_qs(query_string, keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items() if values}


def _parse_cookies(cookie_header) -> dict[str, str]:
    """SimpleCookie load that never raises: junk in -> {} out."""
    if not cookie_header:
        return {}
    try:
        jar = SimpleCookie()
        jar.load(str(cookie_header))
    except Exception:  # CookieError and anything else odd header bytes trigger
        return {}
    try:
        return {key: morsel.value for key, morsel in jar.items()}
    except Exception:
        return {}


def _coerce_body(body) -> bytes:
    if body is None:
        return b""
    if isinstance(body, bytes):
        return body
    if isinstance(body, str):
        return body.encode("utf-8")
    if isinstance(body, (bytearray, memoryview)):
        return bytes(body)
    raise TypeError(f"body must be bytes or str, got {type(body).__name__}")


class Request:
    """One HTTP request, shaped like the subset of Starlette's Request
    the HARK handlers use."""

    __slots__ = (
        "method",
        "path",
        "query_string",
        "query",
        "headers",
        "cookies",
        "client",
        "url",
        "body",
    )

    def __init__(
        self,
        method: str = "GET",
        path: str = "/",
        *,
        query_string: str | None = None,
        query=None,
        headers=None,
        cookies=None,
        client=None,
        client_host: str | None = None,
        url=None,
        scheme: str | None = None,
        body=b"",
    ):
        self.method = str(method or "GET").upper()

        # --- path / query -------------------------------------------------
        raw_path = str(path or "/")
        split_path, split_query = raw_path, ""
        if "?" in raw_path:
            split_path, split_query = raw_path.split("?", 1)
        self.path = split_path or "/"
        if query_string is None:
            query_string = split_query
        self.query_string = query_string or ""
        if query is not None:
            self.query = {str(k): str(v) for k, v in dict(query).items()}
        else:
            self.query = _parse_query(self.query_string)

        # --- headers / cookies --------------------------------------------
        self.headers = headers if isinstance(headers, Headers) else Headers(headers)
        if cookies is not None:
            self.cookies = {str(k): str(v) for k, v in dict(cookies).items()}
        else:
            self.cookies = _parse_cookies(self.headers.get("cookie", ""))

        # --- client ---------------------------------------------------------
        if client is not None:
            self.client = client
        elif client_host is not None:
            self.client = _ClientAddress(host=str(client_host))
        else:
            self.client = _ClientAddress()

        # --- url ------------------------------------------------------------
        self.url = self._build_url(url, scheme)

        # --- body -----------------------------------------------------------
        self.body = _coerce_body(body)

    @staticmethod
    def _build_url(url, scheme: str | None) -> _URL:
        if url is not None and not isinstance(url, str):
            # Caller-supplied URL object (e.g. urllib ParseResult): keep it,
            # unless an explicit scheme override must win — ParseResult and
            # friends are immutable, so assignment would fail silently and
            # drop the override (Task 3 minor). Wrap in _URL instead and
            # keep the original reachable via .raw.
            current = str(getattr(url, "scheme", "") or "")
            if scheme is not None and scheme.lower() != current.lower():
                raw = ""
                try:
                    from urllib.parse import urlunsplit

                    raw = urlunsplit(url)  # type: ignore[arg-type]
                except Exception:
                    raw = str(url)
                return _URL(scheme=str(scheme).lower(), raw=raw)
            return url  # type: ignore[return-value]
        parsed_scheme = ""
        raw = ""
        if isinstance(url, str) and url:
            raw = url
            parsed_scheme = urlsplit(url).scheme or ""
        final_scheme = (scheme or parsed_scheme or "http").lower()
        return _URL(scheme=final_scheme, raw=raw)

    # -- body ----------------------------------------------------------------

    def body_json(self):
        """Parse the raw body as JSON.

        Returns ``None`` for an empty/whitespace-only body (sentinel the
        Router interprets per route). Raises ``ValueError`` on invalid
        JSON or undecodable bytes.
        """
        raw = self.body
        if not raw or not raw.strip():
            return None
        # utf-8-sig tolerates a BOM; strict decode surfaces bad bytes as
        # UnicodeDecodeError (a ValueError subclass).
        text = raw.decode("utf-8-sig")
        return json.loads(text)

    # -- disconnect ------------------------------------------------------------

    async def is_disconnected(self) -> bool:
        """Always ``False`` on the stdlib path (Task 4): the server
        adapter detects disconnects via write errors instead. Async to
        match the FastAPI handler call shape
        (``await request.is_disconnected()``)."""
        return False

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Request({self.method} {self.path!r})"
