"""Pluggable BYO Thinker (BrainClient) supporting OpenAI-compatible and Gemini modes.

- ``openai_compat``: works with any OpenAI-compatible endpoint (9router, OpenRouter, OpenAI,
  Ollama). Never hardcodes private ports in defaults and ALWAYS sends ``"stream": false``.
- ``gemini``: uses ``hark.llm.pool.generate_text`` with ``FAST_TEXT_LADDER``.
- Includes a Ponytail token-bloat detector warning when input tokens unexpectedly spike.
"""

from __future__ import annotations

from dataclasses import dataclass
import copy
import json
import logging
import os
import re
import time
from typing import Any, Callable, Mapping, Optional, Sequence
import urllib.error
import urllib.request

from hark.llm.pool import (
    API_ROOT,
    COOLDOWN_429_SECONDS,
    COOLDOWN_5XX_SECONDS,
    FAST_TEXT_LADDER,
    POOL,
    KeyPool,
    PoolError,
    generate_text,
)

_KEY_REDACT_RE = re.compile(r"(AIza[0-9A-Za-z_\-]{10,}|([?&]key=)[^&\s]+)")


def _scrub_secret_text(text: str) -> str:
    return _KEY_REDACT_RE.sub(lambda m: f"{m.group(2)}[redacted]" if m.group(2) else "[redacted]", str(text or ""))

logger = logging.getLogger(__name__)

VALID_BRAIN_MODES: frozenset[str] = frozenset({"openai_compat", "gemini"})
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
            body = _scrub_secret_text(exc.read().decode("utf-8", errors="replace")[:260])
        except Exception:
            pass
        safe_url = _scrub_secret_text(url)
        hints = {
            401: f"Authentication failed (HTTP 401) for {safe_url}. Check api_key / api_key_env.",
            403: f"Access denied (HTTP 403) for {safe_url}. Check api_key / api_key_env.",
            404: f"Endpoint or model not found (HTTP 404) at {safe_url}: {body}",
            429: f"Rate limited (HTTP 429) by {safe_url}: {body}",
        }
        msg = hints.get(exc.code, f"OpenAI-compatible request failed (HTTP {exc.code}): {body or exc.reason}")
        raise BrainError(_scrub_secret_text(msg), status=exc.code, provider="openai_compat") from None
    except urllib.error.URLError as exc:
        raise BrainError(f"Could not reach {_scrub_secret_text(url)}: {exc.reason}", status=503, provider="openai_compat") from None
    except ValueError as exc:
        raise BrainError(f"Invalid JSON returned by {_scrub_secret_text(url)}: {exc}", status=502, provider="openai_compat") from None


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
    """Unified chat client for OpenAI-compatible proxies and Gemini Pool."""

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
        if self.config.mode == "openai_compat":
            return self._chat_openai_compat(messages, tools=tools, system=system, max_tokens=max_tokens, est_tokens=est_tokens)
        return self._chat_gemini(messages, tools=tools, system=system, max_tokens=max_tokens, est_tokens=est_tokens)

    @staticmethod
    def _lowercase_schema_types(node: Any) -> Any:
        """Recursively lowercase JSON Schema ``type`` values (Gemini STRING -> string)."""
        if isinstance(node, list):
            return [BrainClient._lowercase_schema_types(item) for item in node]
        if isinstance(node, dict):
            return {
                key: (value.lower() if key == "type" and isinstance(value, str) else BrainClient._lowercase_schema_types(value))
                for key, value in node.items()
            }
        return node

    @classmethod
    def _normalize_openai_tools(cls, tool: Any) -> Any:
        """Lowercase schema types under ``function.parameters`` only.

        The registry catalog is Gemini-shaped (OBJECT/STRING/...); OpenAI-compatible
        providers validate strictly and reject uppercase types with HTTP 400.
        The caller's dict is already deep-copied by the caller, so export through
        Gemini path (which uppercases again) stays unaffected.
        """
        if not isinstance(tool, dict):
            return tool
        fn = tool.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("parameters"), dict):
            fn["parameters"] = cls._lowercase_schema_types(fn["parameters"])
        # Bare Gemini declarations ({"name": ..., "parameters": ...}) forwarded
        # by older/custom callers must not leak uppercase types either.
        if isinstance(tool.get("parameters"), dict):
            tool["parameters"] = cls._lowercase_schema_types(tool["parameters"])
        return tool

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
            payload["tools"] = [self._normalize_openai_tools(copy.deepcopy(t)) for t in tools]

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

    @staticmethod
    def _normalize_gemini_schema(schema: Any) -> Any:
        if isinstance(schema, list):
            return [BrainClient._normalize_gemini_schema(x) for x in schema]
        if not isinstance(schema, Mapping):
            return schema
        out: dict[str, Any] = {}
        for k, v in schema.items():
            if k == "type" and isinstance(v, str):
                out[k] = v.upper()
            elif k == "properties" and isinstance(v, Mapping):
                out[k] = {str(pk): BrainClient._normalize_gemini_schema(pv) for pk, pv in v.items()}
            elif k == "items":
                out[k] = BrainClient._normalize_gemini_schema(v)
            elif k in ("enum", "required", "description"):
                out[k] = v
        return out

    @classmethod
    def _openai_tools_to_gemini(cls, tools: Optional[Sequence[Mapping[str, Any]]]) -> list[dict[str, Any]]:
        decls: list[dict[str, Any]] = []
        for item in (tools or ()):
            if not isinstance(item, Mapping):
                continue
            fn = item.get("function") if isinstance(item.get("function"), Mapping) else item
            name = str(fn.get("name") or "").strip()
            if not name:
                continue
            decl: dict[str, Any] = {"name": name, "description": str(fn.get("description") or "")}
            params = fn.get("parameters")
            if isinstance(params, Mapping) and params:
                decl["parameters"] = cls._normalize_gemini_schema(dict(params))
            decls.append(decl)
        return [{"functionDeclarations": decls}] if decls else []

    @staticmethod
    def _messages_to_gemini_contents(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        for msg in messages:
            if not isinstance(msg, Mapping):
                continue
            role = str(msg.get("role") or "user").strip().lower()
            content = msg.get("content", "")
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
            if role == "tool":
                tname = str(msg.get("name") or "tool").strip() or "tool"
                try:
                    parsed = json.loads(text) if isinstance(text, str) and text.strip().startswith("{") else {"output": text}
                except ValueError:
                    parsed = {"output": text}
                if not isinstance(parsed, dict):
                    parsed = {"output": parsed}
                part = {"functionResponse": {"name": tname, "response": parsed}}
                if contents and contents[-1].get("role") == "user" and all(
                    isinstance(p, dict) and "functionResponse" in p for p in contents[-1].get("parts") or []
                ):
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
                continue
            if role == "assistant":
                parts: list[dict[str, Any]] = []
                if text.strip():
                    parts.append({"text": text})
                for tc in (msg.get("tool_calls") or ()):
                    if not isinstance(tc, Mapping):
                        continue
                    tname = str(tc.get("name") or "").strip()
                    targs = tc.get("arguments") or tc.get("args") or {}
                    if tname:
                        parts.append({"functionCall": {"name": tname, "args": targs if isinstance(targs, dict) else {}}})
                if parts:
                    contents.append({"role": "model", "parts": parts})
                continue
            if text.strip():
                contents.append({"role": "user", "parts": [{"text": text}]})
        return contents or [{"role": "user", "parts": [{"text": "Hello"}]}]

    @staticmethod
    def _parse_gemini_response(raw: Any) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        if not isinstance(raw, Mapping):
            return "", [], {}
        candidates = raw.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return "", [], raw.get("usageMetadata") if isinstance(raw.get("usageMetadata"), dict) else {}
        first = candidates[0] if isinstance(candidates[0], Mapping) else {}
        content = first.get("content") if isinstance(first.get("content"), Mapping) else {}
        parts = content.get("parts") if isinstance(content.get("parts"), list) else []
        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for idx, part in enumerate(parts):
            if not isinstance(part, Mapping):
                continue
            if isinstance(part.get("text"), str) and part["text"]:
                texts.append(part["text"])
            fc = part.get("functionCall")
            if isinstance(fc, Mapping) and str(fc.get("name") or "").strip():
                raw_args = fc.get("args")
                tool_calls.append({
                    "id": str(fc.get("id") or f"gcall_{idx + 1}"),
                    "name": str(fc["name"]).strip(),
                    "arguments": dict(raw_args) if isinstance(raw_args, Mapping) else {},
                })
        usage = raw.get("usageMetadata") if isinstance(raw.get("usageMetadata"), dict) else {}
        return "\n".join(texts).strip(), tool_calls, usage

    def _chat_gemini(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Optional[Sequence[Mapping[str, Any]]] = None,
        system: str,
        max_tokens: int,
        est_tokens: int,
    ) -> dict[str, Any]:
        models = tuple(dict.fromkeys((self.config.model, *FAST_TEXT_LADDER))) if self.config.model else FAST_TEXT_LADDER
        gemini_tools = self._openai_tools_to_gemini(tools)
        use_direct_fc = bool(gemini_tools or self._requester is not _post_openai_compat)

        if use_direct_fc:
            payload: dict[str, Any] = {
                "contents": self._messages_to_gemini_contents(messages),
                "generationConfig": {"maxOutputTokens": max(16, int(max_tokens))},
            }
            if system:
                payload["systemInstruction"] = {"parts": [{"text": system}]}
            if gemini_tools:
                payload["tools"] = gemini_tools

            fallback_key = self.config.resolve_api_key()
            last_err: Optional[Exception] = None
            raw_resp: Any = None
            chosen_model = models[0]
            for model_id in models:
                chosen_model = model_id
                keys: list[str] = []
                if self._pool is not None:
                    keys = self._pool.candidate_keys(model_id, fallback_key=fallback_key, scope="generate")
                if not keys and fallback_key:
                    keys = [fallback_key]
                if not keys:
                    if self._requester is _post_openai_compat:
                        last_err = BrainError("No Gemini API key available for BrainClient.", status=412, provider="gemini")
                        break
                    keys = [""]

                url = f"{API_ROOT}/v1beta/models/{model_id}:generateContent"
                succeeded = False
                for key in keys:
                    headers = {"Content-Type": "application/json"}
                    if key:
                        headers["x-goog-api-key"] = key
                    try:
                        raw_resp = self._requester(url, headers, payload, self.config.timeout)
                        if self._pool is not None and key:
                            self._pool.mark_ok(key, model_id, scope="generate")
                        last_err = None
                        succeeded = True
                        break
                    except BrainError as exc:
                        last_err = exc
                        status = int(exc.status or 0)
                        if status in (401, 403, 429, 500, 502, 503, 504):
                            if self._pool is not None and key:
                                cd = COOLDOWN_429_SECONDS if status in (401, 403, 429) else COOLDOWN_5XX_SECONDS
                                self._pool.mark_cooldown(key, model_id, cd, scope="generate")
                            continue
                        if status == 404:
                            break
                        raise
                    except Exception as exc:
                        last_err = BrainError(f"Gemini request failed: {_scrub_secret_text(str(exc))}", status=502, provider="gemini")
                        if self._pool is not None and key:
                            self._pool.mark_cooldown(key, model_id, COOLDOWN_5XX_SECONDS, scope="generate")
                        continue
                if succeeded:
                    break
            if last_err is not None and raw_resp is None:
                raise last_err

            text, tool_calls, raw_usage = self._parse_gemini_response(raw_resp)
            in_tok = int(raw_usage.get("promptTokenCount") or est_tokens)
            out_tok = int(raw_usage.get("candidatesTokenCount") or max(0, len(text) // 4))
            total_tok = int(raw_usage.get("totalTokenCount") or (in_tok + out_tok))
            return {
                "text": text,
                "tool_calls": tool_calls,
                "model": chosen_model,
                "provider": "gemini",
                "usage": {"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": total_tok},
                "warnings": self._check_bloat(est_tokens, in_tok),
                "delegate": False,
            }

        lines = [
            f"{str(m.get('role') or 'user').strip().upper()}: "
            f"{m.get('content', '') if isinstance(m.get('content', ''), str) else json.dumps(m.get('content'), ensure_ascii=False)}"
            for m in messages
        ]
        prompt = "\n".join(lines).strip() or "Hello"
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
