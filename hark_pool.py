"""Auto-rotating Gemini API key pool with workhorse-first model fallback ladders.

Reads the local free-tier key pool (``~/.config/gemini-api/keys.json`` or ``HARK_KEYS_PATH``)
with fallback to the profile's single Hermes key. Tracks per-(key, model) cooldowns on HTTP
429/503 so workhorse models stay responsive even during peak-hour throttling.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Optional, Sequence
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

API_ROOT = "https://generativelanguage.googleapis.com"
COOLDOWN_429_SECONDS = 60.0
COOLDOWN_5XX_SECONDS = 15.0

# Workhorse-first ladders tuned to free-tier RPD/RPM quotas (avoiding peak-hour 429s on small-RPD models).
SEARCH_LADDER: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-lite-latest")
FAST_TEXT_LADDER: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
DECISION_LADDER: tuple[str, ...] = ("gemini-decision-1", "gemini-3.5-flash-lite")


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def _default_pool_path() -> Path:
    raw = os.environ.get("HARK_KEYS_PATH", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config" / "gemini-api" / "keys.json"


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
        logger.debug("hark_pool: could not read %s (%s)", path, exc)

    if fallback_key:
        _add(fallback_key)
    return found


class PoolError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class KeyPool:
    """Thread-safe key rotator with sticky active key and per-(key, model) cooldowns."""

    def __init__(self, keys_loader: Optional[Callable[[], list[str]]] = None) -> None:
        self._lock = threading.Lock()
        self._keys_loader = keys_loader
        self._cooldowns: dict[tuple[str, str, str], float] = {}
        self._sticky: dict[str, str] = {}
        self._stats: dict[str, int] = {"ok": 0, "rotations": 0, "fallbacks": 0}

    def _get_keys(self, fallback_key: str = "") -> list[str]:
        if self._keys_loader is not None:
            return list(self._keys_loader())
        return load_pool_keys(fallback_key=fallback_key)

    def _ordered_keys(self, keys: list[str], model: str, now: float, scope: str = "") -> list[str]:
        if not keys:
            return []
        with self._lock:
            sticky_fp = self._sticky.get(model, "")
            ready: list[str] = []
            cooling: list[tuple[float, str]] = []
            for key in keys:
                fp = _fingerprint(key)
                until = self._cooldowns.get((fp, model, scope), 0.0)
                if until <= now:
                    ready.append(key)
                else:
                    cooling.append((until, key))
        if sticky_fp:
            ready.sort(key=lambda k: 0 if _fingerprint(k) == sticky_fp else 1)
        # Try ready keys first; if every key is cooling, do not hammer them.
        return ready

    def mark_cooldown(self, key: str, model: str, seconds: float, scope: str = "") -> None:
        fp = _fingerprint(key)
        with self._lock:
            self._cooldowns[(fp, model, scope)] = time.monotonic() + seconds
            if self._sticky.get(model) == fp:
                self._sticky.pop(model, None)
            self._stats["rotations"] += 1

    def mark_ok(self, key: str, model: str, scope: str = "") -> None:
        fp = _fingerprint(key)
        with self._lock:
            self._sticky[model] = fp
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
        """Try each model in order across all non-cooling keys; rotate on 429/5xx."""
        keys = self._get_keys(fallback_key=fallback_key)
        if not keys:
            raise PoolError(412, "No Gemini API key available in pool or Hermes settings.")

        last_err: Optional[Exception] = None
        for idx, model in enumerate(models):
            if idx > 0:
                with self._lock:
                    self._stats["fallbacks"] += 1
            candidates = self._ordered_keys(keys, model, time.monotonic(), scope)
            for key in candidates:
                try:
                    result = invoke(key, model)
                    self.mark_ok(key, model, scope)
                    return model, result
                except PoolError as exc:
                    last_err = exc
                    if exc.status == 429:
                        self.mark_cooldown(key, model, COOLDOWN_429_SECONDS, scope)
                        continue
                    if exc.status >= 500:
                        self.mark_cooldown(key, model, COOLDOWN_5XX_SECONDS, scope)
                        continue
                    # 4xx (not 429) is a bad request / auth error; try next key only on 401/403.
                    if exc.status in (401, 403):
                        self.mark_cooldown(key, model, COOLDOWN_429_SECONDS, scope)
                        continue
                    raise
                except OSError as exc:  # a hung or unreachable model must not end the ladder
                    last_err = PoolError(503, f"{model} did not answer: {exc}")
                    self.mark_cooldown(key, model, COOLDOWN_5XX_SECONDS, scope)
                    continue
        if isinstance(last_err, PoolError):
            raise last_err
        raise PoolError(429, "All Gemini API keys are currently cooling down. Try again in a moment.")

    def status(self, fallback_key: str = "") -> dict[str, Any]:
        keys = self._get_keys(fallback_key=fallback_key)
        now = time.monotonic()
        with self._lock:
            cooling = sum(1 for until in self._cooldowns.values() if until > now)
            stats = dict(self._stats)
        return {"keys": len(keys), "cooling_pairs": cooling, **stats}


POOL = KeyPool()


def _post_generate_content(
    key: str,
    model: str,
    payload: dict[str, Any],
    timeout: int = 15,
) -> dict[str, Any]:
    url = f"{API_ROOT}/v1beta/models/{model}:generateContent"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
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
    if not candidates:
        return "", []
    first = candidates[0] if isinstance(candidates[0], dict) else {}
    parts = ((first.get("content") or {}).get("parts")) or []
    text = " ".join(str(p.get("text") or "").strip() for p in parts if isinstance(p, dict) and p.get("text")).strip()
    meta = first.get("groundingMetadata") or {}
    sources: list[str] = []
    for chunk in (meta.get("groundingChunks") or [])[:5]:
        web = chunk.get("web") if isinstance(chunk, dict) else None
        if isinstance(web, dict):
            title = str(web.get("title") or web.get("uri") or "").strip()
            if title and title not in sources:
                sources.append(title[:100])
    return text, sources


def generate_text(
    prompt: str,
    *,
    models: Sequence[str] = FAST_TEXT_LADDER,
    google_search: bool = False,
    system: str = "",
    max_tokens: int = 350,
    timeout: int = 15,
    fallback_key: str = "",
    pool: Optional[KeyPool] = None,
    requester: Optional[Callable[[str, str, dict[str, Any], int], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Run a workhorse-first Gemini request across the rotating key pool."""
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": str(prompt or "").strip()[:8000]}]}],
        "generationConfig": {"maxOutputTokens": max(64, min(int(max_tokens), 2048))},
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system[:2000]}]}
    if google_search:
        payload["tools"] = [{"google_search": {}}]

    use_pool = pool or POOL
    call_fn = requester or _post_generate_content
    used_model, raw = use_pool.call_with_fallback(
        models,
        lambda key, model: call_fn(key, model, payload, timeout),
        scope="search" if google_search else "",
        fallback_key=fallback_key,
    )
    text, sources = _extract_text_and_sources(raw)
    return {"model": used_model, "text": text, "sources": sources}
