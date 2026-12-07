"""Unit tests for ModelRegistry catalog, subsystem bindings, and daily usage ledger."""

from __future__ import annotations

from pathlib import Path

from hark.llm.models import MODEL_REGISTRY, ModelRegistry


def test_builtin_registry_contains_verified_live_and_transcribe_models():
    assert MODEL_REGISTRY.get("gemini-4-live") is not None
    assert MODEL_REGISTRY.get("gemini-3.5-transcribe-live") is not None
    assert MODEL_REGISTRY.get("gemini-4-live-translate") is not None
    assert MODEL_REGISTRY.ladder_for("dictate_live") == ("gemini-3.5-transcribe-live",)
    assert MODEL_REGISTRY.ladder_for("dictate_translate")[0] == "gemini-4-live-translate"
    assert MODEL_REGISTRY.ladder_for("dictate_batch")[0] == "gemini-3.5-transcribe"


def test_usage_ledger_persists_and_scales_effective_quota_by_pool_size(tmp_path: Path):
    usage_file = tmp_path / "model_usage.json"
    reg = ModelRegistry(usage_path=usage_file)
    reg.record_usage("gemini-3.5-transcribe", subsystem="dictate_batch", ok=True, tokens=420)
    reg.record_usage("gemini-3.5-transcribe", subsystem="dictate_batch", ok=False, rate_limited=True)

    reloaded = ModelRegistry(usage_path=usage_file)
    snap = reloaded.snapshot(pool_size=10)
    assert snap["pool_size"] == 10

    transcribe = next(m for m in snap["models"] if m["id"] == "gemini-3.5-transcribe")
    assert transcribe["effective_rpd"] == 10_000
    assert transcribe["usage_today"]["calls"] == 2
    assert transcribe["usage_today"]["errors"] == 1
    assert transcribe["usage_today"]["rate_limited"] == 1
    assert transcribe["usage_today"]["tokens"] == 420
    assert transcribe["usage_today"]["remaining_rpd"] == 9_998
    assert "dictate_batch" in transcribe["subsystems"]

    live = next(m for m in snap["models"] if m["id"] == "gemini-4-live")
    assert live["unlimited_rpd"] is True
    assert live["effective_rpd"] is None
    assert live["effective_tpm"] == 650_000
