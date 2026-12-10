"""Case-insensitive multi-value HTTP headers (stdlib only).

Wraps pairs from any source (``http.server`` headers, a plain dict, an
``email.message.Message``-like object exposing ``.items()``) behind the
small ``.get(name, default)`` surface the handlers use. Header lookups in
HTTP are case-insensitive (RFC 9110 §5.1); ``email.message`` already is,
this class gives dict/pair inputs the same behaviour.

First occurrence wins for repeated headers, matching ``parse_qs``-style
first-value handling used for the query string.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping


def _pairs_from(source) -> list[tuple[str, str]]:
    if source is None:
        return []
    if isinstance(source, Mapping):
        return [(str(k), str(v)) for k, v in source.items()]
    # email.message.Message and http.client.HTTPMessage expose .items().
    items = getattr(source, "items", None)
    if callable(items):
        return [(str(k), str(v)) for k, v in items()]
    if isinstance(source, Iterable):
        pairs: list[tuple[str, str]] = []
        for entry in source:
            if isinstance(entry, (tuple, list)) and len(entry) == 2:
                pairs.append((str(entry[0]), str(entry[1])))
        return pairs
    return []


class Headers:
    """Ordered, case-insensitive header mapping (first value wins)."""

    __slots__ = ("_pairs", "_index")

    def __init__(self, source=None):
        self._pairs = _pairs_from(source)
        self._index: dict[str, str] = {}
        for name, value in self._pairs:
            self._index.setdefault(name.lower(), value)

    def get(self, name: str, default=None):
        return self._index.get(str(name).lower(), default)

    def __getitem__(self, name: str) -> str:
        return self._index[str(name).lower()]

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name.lower() in self._index

    def __iter__(self) -> Iterator[str]:
        return (name for name, _ in self._pairs)

    def __len__(self) -> int:
        return len(self._pairs)

    def items(self) -> list[tuple[str, str]]:
        return list(self._pairs)

    def keys(self) -> list[str]:
        return [name for name, _ in self._pairs]

    def values(self) -> list[str]:
        return [value for _, value in self._pairs]

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Headers({self._pairs!r})"
