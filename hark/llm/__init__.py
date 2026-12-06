"""Hark v3 LLM package: multi-endpoint Gemini pool, pluggable BrainClient, and vector store."""

from __future__ import annotations

from hark.llm.brain import BrainClient, BrainConfig, BrainError
from hark.llm.embeddings import VectorStore
from hark.llm.pool import (
    API_ROOT,
    DECISION_MODEL,
    EMBEDDING_LADDER,
    FAST_TEXT_LADDER,
    POOL,
    SEARCH_LADDER,
    KeyPool,
    PoolError,
    create_decision,
    embed_text,
    generate_text,
    load_pool_keys,
)

__all__ = [
    "API_ROOT",
    "BrainClient",
    "BrainConfig",
    "BrainError",
    "DECISION_MODEL",
    "EMBEDDING_LADDER",
    "FAST_TEXT_LADDER",
    "KeyPool",
    "POOL",
    "PoolError",
    "SEARCH_LADDER",
    "VectorStore",
    "create_decision",
    "embed_text",
    "generate_text",
    "load_pool_keys",
]
