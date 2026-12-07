"""Wave 1 Task 10 tests: per-turn latency telemetry store and 30-prompt Thai audio benchmark cases."""

import json
from pathlib import Path
from hark.core.telemetry import LatencyStore

ROOT = Path(__file__).resolve().parent.parent


def test_latency_store_computes_p50_and_p95(tmp_path: Path):
    store = LatencyStore(tmp_path / "telemetry.jsonl")
    for val in (100, 200, 300, 400, 500, 900, 1200):
        store.record("first_audio_ms", val)
    summary = store.summary()
    assert summary["first_audio_ms"]["count"] == 7
    assert summary["first_audio_ms"]["p50"] == 400.0
    assert summary["first_audio_ms"]["p95"] >= 900.0


def test_wave1_benchmark_cases_cover_30_thai_prompts():
    cases = json.loads((ROOT / "bench/cases_wave1.json").read_text(encoding="utf-8"))
    assert len(cases) == 30
    categories = {c["category"] for c in cases}
    assert {"files", "web_read", "media_tab", "desktop", "memory", "mission", "self_inspect"}.issubset(categories)
    for c in cases:
        assert c["id"] and c["utterance"] and c["expected_tool"]
