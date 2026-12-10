"""Multi-endpoint Gemini API key pool with grounding cooldown, Decisions API, and Embeddings.

Loads keys from the HARK user-data directory's ``keys.json`` (or ``HARK_KEYS_PATH``) plus optional
fallback. An existing legacy ``~/.config/gemini-api/keys.json`` is read when no new file exists. Tracks per-(key, model, scope) cooldowns and a pool-wide ``grounding_disabled_until``
circuit breaker so search grounding 429s never waste dozens of requests.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Optional, Sequence

from hark.core.paths import default_api_keys_path

logger = logging.getLogger(__name__)

API_ROOT = "https://generativelanguage.googleapis.com"
COOLDOWN_429_SECONDS = 60.0
COOLDOWN_5XX_SECONDS = 15.0
GROUNDING_COOLDOWN_SECONDS = 300.0

FAST_TEXT_LADDER: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
SEARCH_LADDER: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-lite-latest")
DECISION_MODEL: str = "gemini-decision-1"
EMBEDDING_LADDER: tuple[str, ...] = ("gemini-embedding-2", "gemini-embedding-001")
VALID_DECISION_TYPES: frozenset[str] = frozenset({"noul", "choice", "score"})


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def _default_pool_path() -> Path:
    return default_api_keys_path()


def load_pool_keys(fallback_key: str = "", pool_path: Optional[Path] = None) -> list[str]:
    """Load unique non-empty API keys from keys.json plus an optional fallback key."""
    path = pool_path or _default_pool_path()
    found: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        if isinstance(raw, dict):
            raw = raw.get("key") or raw.get("api_key") or ""
        val = str(raw or "").strip()
        if val and val not in seen:
            seen.add(val)
            found.append(val)

    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("keys") if isinstance(data, dict) else data
            if isinstance(items, list):
                for item in items:
                    _add(item)
    except (OSError, ValueError) as exc:
        logger.debug("hark.llm.pool: could not read %s (%s)", path, exc)

    if fallback_key:
        _add(fallback_key)
    return found


class PoolError(RuntimeError):
    """Structured HTTP / transport error from a Gemini pool endpoint."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = int(status)


class KeyPool:
    """Thread-safe key rotator with per-(key, model, scope) & pool-wide grounding cooldowns."""

    def __init__(
        self,
        keys_loader: Optional[Callable[[], list[str]]] = None,
        *,
        grounding_cooldown_s: float = GROUNDING_COOLDOWN_SECONDS,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._keys_loader, self._clock = keys_loader, (clock or time.monotonic)
        self._grounding_cooldown_s = max(1.0, float(grounding_cooldown_s))
        self._cooldowns: dict[tuple[str, str, str], float] = {}
        self._sticky: dict[tuple[str, str], str] = {}
        self._grounding_disabled_until = 0.0
        self._stats = {"ok": 0, "rotations": 0, "fallbacks": 0}

    def _now(self) -> float:
        return float(self._clock())

    @property
    def grounding_disabled_until(self) -> float:
        with self._lock:
            return self._grounding_disabled_until

    def is_grounding_cooling(self) -> bool:
        with self._lock:
            return self._grounding_disabled_until > self._now()

    def mark_grounding_cooldown(self, seconds: Optional[float] = None) -> None:
        dur = self._grounding_cooldown_s if seconds is None else max(0.0, float(seconds))
        with self._lock:
            self._grounding_disabled_until = self._now() + dur

    def clear_grounding_cooldown(self) -> None:
        with self._lock:
            self._grounding_disabled_until = 0.0

    def _get_keys(self, fallback_key: str = "") -> list[str]:
        return list(self._keys_loader()) if self._keys_loader is not None else load_pool_keys(fallback_key=fallback_key)

    def _ordered_keys(self, keys: list[str], model: str, now: float, scope: str = "") -> list[str]:
        if not keys:
            return []
        with self._lock:
            sticky_fp = self._sticky.get((model, scope), "")
            ready = [k for k in keys if self._cooldowns.get((_fingerprint(k), model, scope), 0.0) <= now]
        if sticky_fp:
            ready.sort(key=lambda k: 0 if _fingerprint(k) == sticky_fp else 1)
        return ready

    def candidate_keys(self, model: str, *, fallback_key: str = "", scope: str = "") -> list[str]:
        """Return pool keys ordered with sticky winner first, cooling keys omitted (unless all cooling)."""
        keys = self._get_keys(fallback_key=fallback_key)
        if not keys:
            return []
        ready = self._ordered_keys(keys, model, self._now(), scope)
        return ready if ready else keys

    def mark_cooldown(self, key: str, model: str, seconds: float, scope: str = "") -> None:
        fp = _fingerprint(key)
        with self._lock:
            self._cooldowns[(fp, model, scope)] = self._now() + max(0.0, float(seconds))
            if self._sticky.get((model, scope)) == fp:
                self._sticky.pop((model, scope), None)
            self._stats["rotations"] += 1

    def mark_ok(self, key: str, model: str, scope: str = "") -> None:
        fp = _fingerprint(key)
        with self._lock:
            self._sticky[(model, scope)] = fp
            self._cooldowns.pop((fp, model, scope), None)
            self._stats["ok"] += 1

    def call_with_fallback(
        self,
        models: Sequence[str],
        invoke: Callable[[str, str], Any],
        *,
        fallback_key: str = "",
        scope: str = "",
    ) -> tuple[str, Any]:
        """Try each model across ready keys; trip pool-wide grounding cooldown on search 429."""
        if scope == "search" and self.is_grounding_cooling():
            raise PoolError(429, "Search grounding is cooling down pool-wide.")

        keys = self._get_keys(fallback_key=fallback_key)
        if not keys:
            raise PoolError(412, "No Gemini API key available in pool or fallback.")

        last_err: Optional[Exception] = None
        for idx, model in enumerate(models):
            if idx > 0:
                with self._lock:
                    self._stats["fallbacks"] += 1
            for key in self._ordered_keys(keys, model, self._now(), scope):
                try:
                    result = invoke(key, model)
                    self.mark_ok(key, model, scope)
                    return model, result
                except PoolError as exc:
                    last_err = exc
                    if exc.status == 429:
                        self.mark_cooldown(key, model, COOLDOWN_429_SECONDS, scope)
                        if scope == "search":
                            self.mark_grounding_cooldown()
                            raise PoolError(429, f"Search grounding hit 429 on {model}; pool-wide cooldown active.") from None
                        continue
                    if exc.status in (401, 403) or exc.status >= 500:
                        self.mark_cooldown(key, model, COOLDOWN_429_SECONDS if exc.status in (401, 403) else COOLDOWN_5XX_SECONDS, scope)
                        continue
                    if exc.status == 404 and idx + 1 < len(models):
                        break
                    raise
                except OSError as exc:
                    last_err = PoolError(503, f"{model} did not answer: {exc}")
                    self.mark_cooldown(key, model, COOLDOWN_5XX_SECONDS, scope)

        if isinstance(last_err, PoolError):
            raise last_err
        raise PoolError(429, "All Gemini API keys are currently cooling down.")

    def status(self, fallback_key: str = "", *, model: str = FAST_TEXT_LADDER[0]) -> dict[str, Any]:
        """Report pool health: total keys, ready count, cooling pairs, and grounding state."""
        keys = self._get_keys(fallback_key=fallback_key)
        now = self._now()
        with self._lock:
            cooling_pairs = sum(1 for until in self._cooldowns.values() if until > now)
            available = sum(1 for k in keys if self._cooldowns.get((_fingerprint(k), model, ""), 0.0) <= now)
            grounding_rem = max(0.0, self._grounding_disabled_until - now)
            stats = dict(self._stats)
        return {
            "keys": len(keys),
            "available": available,
            "cooling_pairs": cooling_pairs,
            "grounding_cooling": grounding_rem > 0.0,
            "grounding_cooldown_remaining_s": round(grounding_rem, 2),
            **stats,
        }


POOL = KeyPool()


def _post_json(url: str, key: str, payload: dict[str, Any], timeout: int = 15) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise PoolError(exc.code, body or f"HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise PoolError(503, f"Network error: {exc.reason}") from None


def _extract_text_and_sources(resp: dict[str, Any]) -> tuple[str, list[str]]:
    candidates = resp.get("candidates") or []
    if not candidates or not isinstance(candidates[0], dict):
        return "", []
    first = candidates[0]
    parts = ((first.get("content") or {}).get("parts")) or []
    text = " ".join(str(p.get("text") or "").strip() for p in parts if isinstance(p, dict) and p.get("text")).strip()
    sources: list[str] = []
    for chunk in ((first.get("groundingMetadata") or {}).get("groundingChunks") or [])[:5]:
        web = chunk.get("web") if isinstance(chunk, dict) else None
        if isinstance(web, dict):
            title = str(web.get("title") or web.get("uri") or "").strip()
            if title and title not in sources:
                sources.append(title[:100])
    return text, sources


def generate_text(
    prompt: str, *, models: Sequence[str] = FAST_TEXT_LADDER, google_search: bool = False,
    system: str = "", max_tokens: int = 350, timeout: int = 15, fallback_key: str = "",
    pool: Optional[KeyPool] = None,
    requester: Optional[Callable[[str, str, dict[str, Any], int], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Run a generateContent request across the rotating key pool."""
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": str(prompt or "").strip()[:8000]}]}],
        "generationConfig": {"maxOutputTokens": max(16, min(int(max_tokens), 4096))},
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system[:4000]}]}
    if google_search:
        payload["tools"] = [{"google_search": {}}]

    def _call(key: str, model: str) -> dict[str, Any]:
        if requester is not None:
            return requester(key, model, payload, timeout)
        return _post_json(f"{API_ROOT}/v1beta/models/{model}:generateContent", key, payload, timeout=timeout)

    used_model, raw = (pool or POOL).call_with_fallback(
        models, _call, scope="search" if google_search else "", fallback_key=fallback_key
    )
    text, sources = _extract_text_and_sources(raw)
    usage = raw.get("usageMetadata") if isinstance(raw, dict) else {}
    return {"model": used_model, "text": text, "sources": sources, "usage": usage or {}}


def create_decision(
    input_text: str, questions: Mapping[str, Mapping[str, Any]], *, model: str = DECISION_MODEL,
    timeout: int = 15, fallback_key: str = "", pool: Optional[KeyPool] = None,
    requester: Optional[Callable[[str, str, dict[str, Any], int], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Call POST /v1beta/decisions for fast single- or multi-question classification."""
    if not questions:
        raise ValueError("create_decision requires at least one question.")

    normalized_q: dict[str, dict[str, Any]] = {}
    for qid, spec in questions.items():
        if not isinstance(spec, Mapping):
            raise ValueError(f"Question '{qid}' spec must be a mapping.")
        qtype = str(spec.get("type") or "").strip().lower()
        if qtype not in VALID_DECISION_TYPES:
            raise ValueError(f"Unsupported decision question type '{qtype}' for '{qid}'.")
        normalized_q[str(qid)] = {**dict(spec), "type": qtype}

    url = f"{API_ROOT}/v1beta/decisions"

    def _call(key: str, mdl: str) -> dict[str, Any]:
        payload = {"model": mdl, "input": str(input_text or ""), "questions": normalized_q}
        return requester(url, key, payload, timeout) if requester is not None else _post_json(url, key, payload, timeout)

    used_model, raw = (pool or POOL).call_with_fallback((model,), _call, scope="decision", fallback_key=fallback_key)
    answers = raw.get("answers") if isinstance(raw, dict) else {}
    return {"model": used_model, "answers": answers if isinstance(answers, dict) else {}, "raw": raw}


def embed_text(
    text: str, *, model: str = "gemini-embedding-2", task_type: Optional[str] = None,
    output_dimensionality: Optional[int] = None, timeout: int = 15, fallback_key: str = "",
    pool: Optional[KeyPool] = None,
    requester: Optional[Callable[[str, str, dict[str, Any], int], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Call POST /v1beta/models/{model}:embedContent with fallback to gemini-embedding-001."""
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("embed_text requires non-empty text.")

    ladder = tuple(dict.fromkeys((model, *EMBEDDING_LADDER)))

    def _call(key: str, mdl: str) -> dict[str, Any]:
        url = f"{API_ROOT}/v1beta/models/{mdl}:embedContent"
        payload: dict[str, Any] = {"model": f"models/{mdl}", "content": {"parts": [{"text": clean}]}}
        if task_type:
            payload["taskType"] = task_type
        if output_dimensionality is not None:
            payload["outputDimensionality"] = int(output_dimensionality)
        return requester(url, key, payload, timeout) if requester is not None else _post_json(url, key, payload, timeout)

    used_model, raw = (pool or POOL).call_with_fallback(ladder, _call, scope="embed", fallback_key=fallback_key)
    emb = raw.get("embedding") if isinstance(raw, dict) else None
    raw_vals = emb.get("values") if isinstance(emb, dict) else None
    if not isinstance(raw_vals, list) or not raw_vals:
        raise PoolError(502, f"Embedding response from {used_model} contained no vector values.")
    values = [float(v) for v in raw_vals]
    return {"model": used_model, "values": values, "dim": len(values)}
