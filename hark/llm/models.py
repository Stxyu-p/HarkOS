"""Model Registry, Capability Routing & Daily Quota Usage Ledger.

Separates *what models exist, their quotas, and which HARK subsystems bind to
them* from the API key pool (`hark.llm.pool`). Persists lightweight daily usage
counters (calls, 429s, errors, estimated tokens) to ``model_usage.json`` inside
the active HARK user-data directory so the UI and routing layer can inspect
real headroom across the 10-key pool.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
import json
import os
from pathlib import Path
import threading
from typing import Any, Optional

from hark_paths import resolve_user_paths


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    api: str  # "live" | "generate_content" | "decision" | "embedding"
    rpm: Optional[int] = None   # None = Unlimited
    tpm: Optional[int] = None
    rpd: Optional[int] = None   # None = Unlimited (per key)
    capabilities: tuple[str, ...] = ()
    notes: str = ""

    def to_dict(self, *, pool_size: int = 1, usage: Optional[dict[str, Any]] = None, subsystems: Optional[list[str]] = None) -> dict[str, Any]:
        keys = max(1, int(pool_size or 1))
        eff_rpd = None if self.rpd is None else self.rpd * keys
        eff_tpm = None if self.tpm is None else self.tpm * keys
        u = usage or {}
        calls = int(u.get("calls") or 0)
        remaining_rpd = None if eff_rpd is None else max(0, eff_rpd - calls)
        return {
            "id": self.id,
            "display_name": self.display_name,
            "api": self.api,
            "rpm": self.rpm,
            "tpm": self.tpm,
            "rpd": self.rpd,
            "effective_rpd": eff_rpd,
            "effective_tpm": eff_tpm,
            "unlimited_rpd": self.rpd is None,
            "capabilities": list(self.capabilities),
            "subsystems": list(subsystems or []),
            "notes": self.notes,
            "usage_today": {
                "calls": calls,
                "errors": int(u.get("errors") or 0),
                "rate_limited": int(u.get("rate_limited") or 0),
                "tokens": int(u.get("tokens") or 0),
                "remaining_rpd": remaining_rpd,
            },
        }


# Verified exact API model IDs (checked against /v1beta/models on 2026-12-07).
BUILTIN_MODELS: tuple[ModelSpec, ...] = (
    ModelSpec("gemini-4-live", "Gemini 4 Live", "live", rpm=None, tpm=65_000, rpd=None,
              capabilities=("voice", "full_duplex", "tools"), notes="Primary full-duplex voice assistant"),
    ModelSpec("gemini-4-live-translate", "Gemini 4 Live Translate", "live", rpm=None, tpm=20_000, rpd=None,
              capabilities=("voice", "translate"), notes="Real-time voice translation"),
    ModelSpec("gemini-3.8-live", "Gemini 3.8 Live", "live", rpm=None, tpm=65_000, rpd=None,
              capabilities=("voice", "full_duplex", "tools"), notes="Secondary full-duplex voice fallback"),
    ModelSpec("gemini-3.8-live-extended-thinking", "Gemini 3.8 Live Extended Thinking", "live", rpm=None, tpm=65_000, rpd=None,
              capabilities=("voice", "reasoning"), notes="Deep reasoning live voice sessions"),
    ModelSpec("gemini-3.5-transcribe-live", "Gemini 3.5 Transcribe Live", "live", rpm=None, tpm=20_000, rpd=None,
              capabilities=("transcribe", "streaming_stt"), notes="Live streaming speech-to-text"),
    ModelSpec("gemini-3.5-live-translate-preview", "Gemini 3.5 Live Translate", "live", rpm=None, tpm=20_000, rpd=None,
              capabilities=("voice", "translate"), notes="Fallback live translator"),
    ModelSpec("gemini-3.1-flash-live-preview", "Gemini 3 Flash Live", "live", rpm=None, tpm=65_000, rpd=None,
              capabilities=("voice", "full_duplex"), notes="Fast Live fallback"),
    ModelSpec("gemini-2.5-flash-native-audio-latest", "Gemini 2.5 Flash Native Audio", "live", rpm=None, tpm=1_000_000, rpd=None,
              capabilities=("voice", "full_duplex"), notes="High-TPM Live fallback (1M TPM)"),
    ModelSpec("gemini-3.5-transcribe", "Gemini 3.5 Transcribe", "generate_content", rpm=15, tpm=250_000, rpd=1_000,
              capabilities=("transcribe", "batch_stt"), notes="Dedicated batch audio transcription"),
    ModelSpec("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", "generate_content", rpm=15, tpm=250_000, rpd=1_000,
              capabilities=("text", "cleanup", "batch_stt"), notes="Fast text cleanup & STT fallback"),
    ModelSpec("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite", "generate_content", rpm=15, tpm=250_000, rpd=1_000,
              capabilities=("text", "cleanup"), notes="Secondary fast text workhorse"),
    ModelSpec("gemma-4-31b-it", "Gemma 4 31B IT", "generate_content", rpm=30, tpm=15_000, rpd=14_400,
              capabilities=("text",), notes="High-RPD open-weights fallback"),
    ModelSpec("gemini-2.5-flash-lite", "Gemini 2.5 Flash-Lite", "generate_content", rpm=15, tpm=250_000, rpd=1_500,
              capabilities=("search", "text"), notes="Web grounding workhorse (1,500 RPD/key)"),
    ModelSpec("gemini-2.5-flash", "Gemini 2.5 Flash", "generate_content", rpm=10, tpm=250_000, rpd=250,
              capabilities=("search", "text"), notes="Secondary web grounding model"),
    ModelSpec("gemini-decision-1", "Gemini Decision 1", "decision", rpm=15, tpm=None, rpd=1_000,
              capabilities=("decision",), notes="Calibrated yes/no/choice/rubric decisions"),
    ModelSpec("gemini-embedding-2", "Gemini Embedding 2", "embedding", rpm=100, tpm=None, rpd=1_000,
              capabilities=("embedding",), notes="Primary local vector embeddings"),
    ModelSpec("gemini-embedding-001", "Gemini Embedding 001", "embedding", rpm=100, tpm=None, rpd=1_000,
              capabilities=("embedding",), notes="Fallback vector embeddings"),
)

SUBSYSTEM_BINDINGS: dict[str, tuple[str, ...]] = {
    "voice_assistant": (
        "gemini-4-live",
        "gemini-3.8-live",
        "gemini-3.1-flash-live-preview",
        "gemini-2.5-flash-native-audio-latest",
    ),
    "voice_reasoning": (
        "gemini-3.8-live-extended-thinking",
        "gemini-4-live",
    ),
    "dictate_live": (
        "gemini-3.5-transcribe-live",
    ),
    "dictate_batch": (
        "gemini-3.5-transcribe",
        "gemini-3.5-flash-lite",
    ),
    "dictate_translate": (
        "gemini-4-live-translate",
        "gemini-3.5-live-translate-preview",
    ),
    "fast_text": (
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemma-4-31b-it",
    ),
    "web_search": (
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
    ),
    "decision": (
        "gemini-decision-1",
        "gemini-3.5-flash-lite",
    ),
    "embeddings": (
        "gemini-embedding-2",
        "gemini-embedding-001",
    ),
}


def _today_key() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d")


class ModelRegistry:
    """Central catalog of Gemini models, subsystem bindings, and daily usage counters."""

    def __init__(self, usage_path: Optional[Path] = None) -> None:
        self._models: dict[str, ModelSpec] = {m.id: m for m in BUILTIN_MODELS}
        self._bindings: dict[str, tuple[str, ...]] = dict(SUBSYSTEM_BINDINGS)
        self._usage_path = Path(usage_path) if usage_path is not None else None
        self._lock = threading.Lock()
        self._cache: dict[str, dict[str, dict[str, int]]] = {}

    def _resolve_usage_path(self) -> Path:
        return self._usage_path or (resolve_user_paths().root / "model_usage.json")

    def _load_usage_locked(self) -> dict[str, dict[str, dict[str, int]]]:
        path = self._resolve_usage_path()
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._cache = raw
                    return self._cache
            except (OSError, ValueError):
                pass
        return self._cache

    def _save_usage_locked(self) -> None:
        path = self._resolve_usage_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._cache, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass

    def get(self, model_id: str) -> Optional[ModelSpec]:
        return self._models.get(str(model_id or "").strip())

    def ladder_for(self, subsystem: str) -> tuple[str, ...]:
        return self._bindings.get(str(subsystem or "").strip(), ())

    def record_usage(
        self,
        model_id: str,
        *,
        subsystem: str = "",
        ok: bool = True,
        rate_limited: bool = False,
        tokens: int = 0,
    ) -> dict[str, int]:
        mid = str(model_id or "").strip()
        if not mid:
            return {}
        day = _today_key()
        with self._lock:
            data = self._load_usage_locked()
            # Keep only the 7 most recent days so the file stays tiny.
            if len(data) > 7:
                for old_day in sorted(data.keys())[:-7]:
                    data.pop(old_day, None)
            day_map = data.setdefault(day, {})
            entry = day_map.setdefault(mid, {"calls": 0, "errors": 0, "rate_limited": 0, "tokens": 0})
            entry["calls"] = int(entry.get("calls", 0)) + 1
            if not ok:
                entry["errors"] = int(entry.get("errors", 0)) + 1
            if rate_limited:
                entry["rate_limited"] = int(entry.get("rate_limited", 0)) + 1
            if tokens > 0:
                entry["tokens"] = int(entry.get("tokens", 0)) + int(tokens)
            self._save_usage_locked()
            return dict(entry)

    def snapshot(self, *, pool_size: int = 1) -> dict[str, Any]:
        day = _today_key()
        with self._lock:
            data = self._load_usage_locked()
            today_usage = dict(data.get(day) or {})

        by_model_subsystems: dict[str, list[str]] = {}
        for sub, ladder in self._bindings.items():
            for mid in ladder:
                by_model_subsystems.setdefault(mid, []).append(sub)

        models = [
            spec.to_dict(
                pool_size=pool_size,
                usage=today_usage.get(spec.id),
                subsystems=by_model_subsystems.get(spec.id, []),
            )
            for spec in self._models.values()
        ]
        return {
            "date": day,
            "pool_size": max(1, int(pool_size or 1)),
            "models": models,
            "subsystems": {k: list(v) for k, v in self._bindings.items()},
        }


MODEL_REGISTRY = ModelRegistry()
__all__ = ["BUILTIN_MODELS", "MODEL_REGISTRY", "ModelRegistry", "ModelSpec", "SUBSYSTEM_BINDINGS"]
