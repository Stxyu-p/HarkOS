"""Pluggable BYO Thinker (BrainClient) supporting Hermes, OpenAI-compatible, and Gemini modes.

- ``hermes``: returns a clean auto-delegation signal so the host routes to Hermes runtime.
- ``openai_compat``: works with any OpenAI-compatible endpoint (9router, OpenRouter, OpenAI,
  Ollama). Never hardcodes private ports in defaults and ALWAYS sends ``"stream": false``.
- ``gemini``: uses ``hark.llm.pool.generate_text`` with ``FAST_TEXT_LADDER``.
- Includes a Ponytail token-bloat detector warning when input tokens unexpectedly spike.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
import time
from typing import Any, Callable, Mapping, Optional, Sequence
import urllib.error
import urllib.request

from hark.llm.pool import FAST_TEXT_LADDER, POOL, KeyPool, PoolError, generate_text

logger = logging.getLogger(__name__)

VALID_BRAIN_MODES: frozenset[str] = frozenset({"hermes", "openai_compat", "gemini"})
DEFAULT_TOKEN_BLOAT_THRESHOLD = 12000


class BrainError(RuntimeError):
    """Actionable error raised when a configured brain backend fails."""

    def __init__(self, message: str, *, status: Optional[int] = None, provider: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.provider = provider


@dataclass
class BrainConfig:
    """Declarative configuration for BrainClient (zero hardcoded private ports)."""

    mode: str = "gemini"
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    api_key_env: str = ""
    timeout: float = 30.0
    token_bloat_threshold: int = DEFAULT_TOKEN_BLOAT_THRESHOLD

    def __post_init__(self) -> None:
        self.mode = str(self.mode or "gemini").strip().lower()
        if self.mode not in VALID_BRAIN_MODES:
            raise ValueError(f"Unsupported brain mode '{self.mode}'. Expected one of {sorted(VALID_BRAIN_MODES)}.")
        self.base_url = str(self.base_url or "").strip()
        self.model = str(self.model or "").strip()
        self.api_key = str(self.api_key or "").strip()
        self.api_key_env = str(self.api_key_env or "").strip()
        self.timeout = max(1.0, float(self.timeout))
        self.token_bloat_threshold = max(256, int(self.token_bloat_threshold))

    def resolve_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        return os.environ.get(self.api_key_env, "").strip() if self.api_key_env else ""

    @classmethod
    def from_any(cls, cfg: "BrainConfig | Mapping[str, Any] | None") -> "BrainConfig":
        if cfg is None:
            return cls()
        if isinstance(cfg, cls):
            return cfg
        if isinstance(cfg, Mapping):
            allowed = set(cls.__dataclass_fields__)
            return cls(**{k: v for k, v in cfg.items() if k in allowed})
        raise TypeError(f"Expected BrainConfig or mapping, got {type(cfg).__name__}")


def _estimate_input_tokens(messages: Sequence[Mapping[str, Any]], system: str, tools: Any) -> int:
    chars = len(system or "")
    for msg in messages:
        content = msg.get("content", "")
        chars += len(content) if isinstance(content, str) else len(json.dumps(content, ensure_ascii=False, default=str))
    if tools:
        chars += len(json.dumps(tools, ensure_ascii=False, default=str))
    return max(1, chars // 4)


def _post_openai_compat(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:260]
        except Exception:
            pass
        hints = {
            401: f"Authentication failed (HTTP 401) for {url}. Check api_key / api_key_env.",
            403: f"Access denied (HTTP 403) for {url}. Check api_key / api_key_env.",
            404: f"Endpoint or model not found (HTTP 404) at {url}: {body}",
            429: f"Rate limited (HTTP 429) by {url}: {body}",
        }
        msg = hints.get(exc.code, f"OpenAI-compatible request failed (HTTP {exc.code}): {body or exc.reason}")
        raise BrainError(msg, status=exc.code, provider="openai_compat") from None
    except urllib.error.URLError as exc:
        raise BrainError(f"Could not reach {url}: {exc.reason}", status=503, provider="openai_compat") from None
    except ValueError as exc:
        raise BrainError(f"Invalid JSON returned by {url}: {exc}", status=502, provider="openai_compat") from None


def _parse_openai_tool_calls(raw_calls: Any) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    if not isinstance(raw_calls, list):
        return parsed
    for idx, call in enumerate(raw_calls):
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = str(fn.get("name") or call.get("name") or "").strip()
        raw_args = fn.get("arguments", call.get("arguments", {}))
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                args = {"_raw": raw_args}
        elif isinstance(raw_args, dict):
            args = dict(raw_args)
        else:
            args = {}
        parsed.append({"id": str(call.get("id") or f"call_{idx}"), "name": name, "arguments": args})
    return parsed


class BrainClient:
    """Unified chat client for Hermes delegation, OpenAI-compatible proxies, and Gemini Pool."""

    def __init__(
        self,
        config: BrainConfig | Mapping[str, Any] | None = None,
        *,
        pool: Optional[KeyPool] = None,
        requester: Optional[Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]] = None,
    ) -> None:
        self.config = BrainConfig.from_any(config)
        self._pool = pool or POOL
        self._requester = requester or _post_openai_compat

    def _check_bloat(self, estimated: int, reported: int) -> list[str]:
        peak = max(int(estimated), int(reported))
        if peak <= self.config.token_bloat_threshold:
            return []
        msg = (
            f"Ponytail token-bloat warning: input tokens ({peak}) exceeded "
            f"threshold ({self.config.token_bloat_threshold}). Trim context or fold tool output."
        )
        logger.warning(msg)
        return [msg]

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Optional[Sequence[Mapping[str, Any]]] = None,
        system: str = "",
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        """Run a unified chat turn across the configured brain backend."""
        est_tokens = _estimate_input_tokens(messages, system, tools)
        if self.config.mode == "hermes":
            return {
                "text": "",
                "tool_calls": [],
                "model": self.config.model or "hermes",
                "provider": "hermes",
                "usage": {"input_tokens": est_tokens, "output_tokens": 0, "total_tokens": est_tokens},
                "warnings": self._check_bloat(est_tokens, 0),
                "delegate": True,
            }
        if self.config.mode == "openai_compat":
            return self._chat_openai_compat(messages, tools=tools, system=system, max_tokens=max_tokens, est_tokens=est_tokens)
        return self._chat_gemini(messages, system=system, max_tokens=max_tokens, est_tokens=est_tokens)

    def _chat_openai_compat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Optional[Sequence[Mapping[str, Any]]],
        system: str,
        max_tokens: int,
        est_tokens: int,
    ) -> dict[str, Any]:
        if not self.config.base_url:
            raise BrainError("openai_compat mode requires an explicit base_url (no default port is assumed).", status=400, provider="openai_compat")
        if not self.config.model:
            raise BrainError("openai_compat mode requires a model name.", status=400, provider="openai_compat")

        base = self.config.base_url.rstrip("/")
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        wire_messages = ([{"role": "system", "content": system}] if system else []) + [dict(m) for m in messages]
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": wire_messages,
            "max_tokens": max(16, int(max_tokens)),
            "stream": False,
        }
        if tools:
            payload["tools"] = [dict(t) for t in tools]

        headers = {"Content-Type": "application/json"}
        api_key = self.config.resolve_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        raw = self._requester(url, headers, payload, self.config.timeout)
        choices = raw.get("choices") or []
        first = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        text = str(message.get("content") or "").strip()
        raw_usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        in_tok = int(raw_usage.get("prompt_tokens") or raw_usage.get("input_tokens") or est_tokens)
        out_tok = int(raw_usage.get("completion_tokens") or raw_usage.get("output_tokens") or max(0, len(text) // 4))
        total_tok = int(raw_usage.get("total_tokens") or (in_tok + out_tok))
        return {
            "text": text,
            "tool_calls": _parse_openai_tool_calls(message.get("tool_calls")),
            "model": str(raw.get("model") or self.config.model),
            "provider": "openai_compat",
            "usage": {"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": total_tok},
            "warnings": self._check_bloat(est_tokens, in_tok),
            "delegate": False,
        }

    def _chat_gemini(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        system: str,
        max_tokens: int,
        est_tokens: int,
    ) -> dict[str, Any]:
        lines = [
            f"{str(m.get('role') or 'user').strip().upper()}: "
            f"{m.get('content', '') if isinstance(m.get('content', ''), str) else json.dumps(m.get('content'), ensure_ascii=False)}"
            for m in messages
        ]
        prompt = "\n".join(lines).strip() or "Hello"
        models = tuple(dict.fromkeys((self.config.model, *FAST_TEXT_LADDER))) if self.config.model else FAST_TEXT_LADDER
        try:
            res = generate_text(
                prompt,
                models=models,
                system=system,
                max_tokens=max_tokens,
                timeout=int(self.config.timeout),
                fallback_key=self.config.resolve_api_key(),
                pool=self._pool,
            )
        except PoolError as exc:
            raise BrainError(f"Gemini pool error ({exc.status}): {exc}", status=exc.status, provider="gemini") from None

        raw_usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
        text = str(res.get("text") or "")
        in_tok = int(raw_usage.get("promptTokenCount") or est_tokens)
        out_tok = int(raw_usage.get("candidatesTokenCount") or max(0, len(text) // 4))
        total_tok = int(raw_usage.get("totalTokenCount") or (in_tok + out_tok))
        return {
            "text": text,
            "tool_calls": [],
            "model": str(res.get("model") or models[0]),
            "provider": "gemini",
            "usage": {"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": total_tok},
            "warnings": self._check_bloat(est_tokens, in_tok),
            "delegate": False,
        }

    def test_connection(self) -> dict[str, Any]:
        """Lightweight connectivity probe designed for the Settings UI."""
        t0 = time.monotonic()
        mode = self.config.mode
        if mode == "hermes":
            return {
                "ok": True,
                "provider": "hermes",
                "model": self.config.model or "hermes",
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "message": "Hermes auto-delegation mode is active.",
            }
        try:
            res = self.chat([{"role": "user", "content": "Reply with OK"}], max_tokens=16)
            return {
                "ok": True,
                "provider": res["provider"],
                "model": res["model"],
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "message": f"Connected to {res['model']}.",
            }
        except (BrainError, PoolError, ValueError) as exc:
            return {
                "ok": False,
                "provider": mode,
                "model": self.config.model or (FAST_TEXT_LADDER[0] if mode == "gemini" else ""),
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "message": str(exc),
            }
