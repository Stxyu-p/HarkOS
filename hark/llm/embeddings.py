"""Lightweight local SQLite vector store with lazy numpy and Windows-safe WAL discipline.

Stores embeddings in ``~/.hark/vectors.sqlite`` (overridable via ``db_path``) using:
- ``PRAGMA journal_mode=WAL`` and ``PRAGMA busy_timeout=5000``
- Explicit ``BEGIN IMMEDIATE`` write transactions
- Explicit ``conn.close()`` inside ``finally`` blocks so Windows never holds orphaned file locks
- Lazy ``import numpy`` (falls back cleanly to stdlib math if numpy is absent)
- ``hark.llm.pool.embed_text`` (``gemini-embedding-2`` -> ``gemini-embedding-001``) by default
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import sqlite3
import struct
import time
from typing import Any, Callable, Optional, Sequence

from hark.llm.pool import POOL, KeyPool, embed_text

def _default_vector_db_path() -> Path:
    from hark.core.paths import resolve_user_paths
    return resolve_user_paths().root / "vectors.sqlite"


DEFAULT_VECTOR_DB_PATH = _default_vector_db_path()


def _lazy_numpy() -> Any:
    """Import numpy lazily; return None if not installed."""
    try:
        import numpy as np  # type: ignore[import-not-found]
        return np
    except ImportError:
        return None


def _pack_vector(values: Sequence[float]) -> bytes:
    np = _lazy_numpy()
    if np is not None:
        return np.asarray(values, dtype=np.float32).tobytes()
    return struct.pack(f"<{len(values)}f", *(float(v) for v in values))


def _cosine_similarity(query_vec: Sequence[float], blob: bytes, dim: int, np_mod: Any) -> float:
    if dim <= 0 or len(query_vec) != dim:
        return -1.0
    if np_mod is not None:
        q = np_mod.asarray(query_vec, dtype=np_mod.float32)
        v = np_mod.frombuffer(blob, dtype=np_mod.float32, count=dim)
        q_norm = float(np_mod.linalg.norm(q))
        v_norm = float(np_mod.linalg.norm(v))
        if q_norm == 0.0 or v_norm == 0.0:
            return 0.0
        return float(np_mod.dot(q, v) / (q_norm * v_norm))

    vec = struct.unpack(f"<{dim}f", blob)
    dot = sum(float(a) * float(b) for a, b in zip(query_vec, vec))
    q_norm = math.sqrt(sum(float(a) * float(a) for a in query_vec))
    v_norm = math.sqrt(sum(float(b) * float(b) for b in vec))
    if q_norm == 0.0 or v_norm == 0.0:
        return 0.0
    return dot / (q_norm * v_norm)


class VectorStore:
    """Local SQLite WAL cosine-similarity vector store."""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        *,
        pool: Optional[KeyPool] = None,
        embedder: Optional[Callable[[str], Sequence[float] | dict[str, Any]]] = None,
        model: str = "gemini-embedding-2",
    ) -> None:
        self.db_path = Path(db_path).expanduser() if db_path is not None else _default_vector_db_path()
        self._pool = pool or POOL
        self._embedder = embedder
        self._model = model
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _ensure_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS vectors (
                    id TEXT PRIMARY KEY,
                    namespace TEXT NOT NULL DEFAULT 'default',
                    text TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    model TEXT NOT NULL DEFAULT '',
                    dim INTEGER NOT NULL,
                    embedding BLOB NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_vectors_ns ON vectors(namespace)")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _compute_embedding(self, text: str) -> tuple[list[float], str]:
        if self._embedder is not None:
            res = self._embedder(text)
            if isinstance(res, dict):
                vals = [float(v) for v in res["values"]]
                return vals, str(res.get("model") or self._model)
            return [float(v) for v in res], self._model

        res = embed_text(text, model=self._model, pool=self._pool)
        return [float(v) for v in res["values"]], str(res["model"])

    def upsert(
        self,
        doc_id: str,
        text: str,
        *,
        metadata: Optional[dict[str, Any]] = None,
        namespace: str = "default",
        embedding: Optional[Sequence[float]] = None,
    ) -> dict[str, Any]:
        """Insert or update a document and its embedding vector."""
        clean_id = str(doc_id or "").strip()
        if not clean_id:
            raise ValueError("doc_id must be non-empty.")

        if embedding is not None:
            values = [float(v) for v in embedding]
            used_model = self._model
        else:
            values, used_model = self._compute_embedding(text)

        if not values:
            raise ValueError("Embedding vector must be non-empty.")

        blob = _pack_vector(values)
        meta_dict = dict(metadata) if isinstance(metadata, dict) else {}
        now = time.time()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO vectors (id, namespace, text, metadata_json, model, dim, embedding, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    namespace=excluded.namespace,
                    text=excluded.text,
                    metadata_json=excluded.metadata_json,
                    model=excluded.model,
                    dim=excluded.dim,
                    embedding=excluded.embedding,
                    updated_at=excluded.updated_at
                """,
                (
                    clean_id,
                    str(namespace or "default"),
                    str(text or ""),
                    json.dumps(meta_dict, ensure_ascii=False),
                    used_model,
                    len(values),
                    blob,
                    now,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        return {
            "id": clean_id,
            "namespace": str(namespace or "default"),
            "dim": len(values),
            "model": used_model,
            "updated_at": now,
        }

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        namespace: Optional[str] = "default",
        min_score: float = -1.0,
        query_embedding: Optional[Sequence[float]] = None,
    ) -> list[dict[str, Any]]:
        """Return top-k documents ranked by cosine similarity."""
        limit = max(1, int(top_k))
        if query_embedding is not None:
            q_vec = [float(v) for v in query_embedding]
        else:
            q_vec, _ = self._compute_embedding(query)

        conn = self._connect()
        try:
            if namespace is not None:
                rows = conn.execute(
                    "SELECT id, namespace, text, metadata_json, model, dim, embedding FROM vectors WHERE namespace = ?",
                    (namespace,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, namespace, text, metadata_json, model, dim, embedding FROM vectors"
                ).fetchall()
        finally:
            conn.close()

        np_mod = _lazy_numpy()
        scored: list[dict[str, Any]] = []
        for row_id, row_ns, row_text, meta_json, row_model, dim, blob in rows:
            score = _cosine_similarity(q_vec, blob, int(dim), np_mod)
            if score < float(min_score):
                continue
            try:
                meta = json.loads(meta_json) if meta_json else {}
            except ValueError:
                meta = {}
            scored.append(
                {
                    "id": row_id,
                    "namespace": row_ns,
                    "text": row_text,
                    "metadata": meta,
                    "model": row_model,
                    "score": round(float(score), 6),
                }
            )

        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:limit]

    def delete(self, doc_id: str, *, namespace: Optional[str] = None) -> bool:
        """Delete a document by ID (optionally scoped to *namespace*). Returns True if deleted."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if namespace is not None:
                cur = conn.execute("DELETE FROM vectors WHERE id = ? AND namespace = ?", (doc_id, namespace))
            else:
                cur = conn.execute("DELETE FROM vectors WHERE id = ?", (doc_id,))
            deleted = cur.rowcount > 0
            conn.execute("COMMIT")
            return deleted
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def get(self, doc_id: str) -> Optional[dict[str, Any]]:
        """Retrieve a single stored record without its raw float blob."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, namespace, text, metadata_json, model, dim, updated_at FROM vectors WHERE id = ?",
                (doc_id,),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        try:
            meta = json.loads(row[3]) if row[3] else {}
        except ValueError:
            meta = {}
        return {
            "id": row[0],
            "namespace": row[1],
            "text": row[2],
            "metadata": meta,
            "model": row[4],
            "dim": row[5],
            "updated_at": row[6],
        }

    def count(self, namespace: Optional[str] = None) -> int:
        """Count stored vectors globally or within a namespace."""
        conn = self._connect()
        try:
            if namespace is not None:
                row = conn.execute("SELECT COUNT(*) FROM vectors WHERE namespace = ?", (namespace,)).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM vectors").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
