"""Compatibility shim re-exporting the v3 multi-endpoint Gemini key pool from ``hark.llm.pool``."""

from __future__ import annotations

from pathlib import Path
import sys

_ROOT = str(Path(__file__).resolve().parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from hark.llm.pool import (  # noqa: E402,F401
    API_ROOT,
    COOLDOWN_429_SECONDS,
    COOLDOWN_5XX_SECONDS,
    DECISION_MODEL,
    EMBEDDING_LADDER,
    FAST_TEXT_LADDER,
    GROUNDING_COOLDOWN_SECONDS,
    KeyPool,
    POOL,
    PoolError,
    SEARCH_LADDER,
    VALID_DECISION_TYPES,
    _default_pool_path,
    _extract_text_and_sources,
    _fingerprint,
    _post_json,
    create_decision,
    embed_text,
    generate_text,
    load_pool_keys,
)

DECISION_LADDER: tuple[str, ...] = ("gemini-decision-1", "gemini-3.5-flash-lite")

__all__ = [
    "API_ROOT",
    "COOLDOWN_429_SECONDS",
    "COOLDOWN_5XX_SECONDS",
    "GROUNDING_COOLDOWN_SECONDS",
    "SEARCH_LADDER",
    "FAST_TEXT_LADDER",
    "DECISION_LADDER",
    "DECISION_MODEL",
    "EMBEDDING_LADDER",
    "VALID_DECISION_TYPES",
    "KeyPool",
    "POOL",
    "PoolError",
    "load_pool_keys",
    "generate_text",
    "create_decision",
    "embed_text",
]
