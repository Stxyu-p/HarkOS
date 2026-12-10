"""Per-turn latency telemetry logger (local JSONL + p50/p95 summary) for hark Wave 1."""

from __future__ import annotations

import datetime as _dt
import json
import math
from pathlib import Path
import threading
from typing import Any, Optional

from hark.core.paths import resolve_user_paths

MAX_TELEMETRY_LINES = 2000


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 1)
    idx = int(math.ceil((pct / 100.0) * len(sorted_vals))) - 1
    idx = max(0, min(len(sorted_vals) - 1, idx))
    return round(sorted_vals[idx], 1)


class LatencyStore:
    """Thread-safe bounded JSONL store for per-turn latency metrics."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else (resolve_user_paths().root / "telemetry.jsonl")
        self._lock = threading.Lock()

    def record(self, kind: str, ms: float, *, meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        clean_kind = str(kind or "").strip()[:64]
        if not clean_kind:
            raise ValueError("kind is required")
        val = round(max(0.0, float(ms)), 1)
        row: dict[str, Any] = {"ts": _now_iso(), "kind": clean_kind, "ms": val}
        if isinstance(meta, dict) and meta:
            row["meta"] = {str(k)[:40]: v for k, v in list(meta.items())[:10] if isinstance(v, (str, int, float, bool))}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def summary(self, limit: int = 200) -> dict[str, dict[str, float]]:
        with self._lock:
            if not self.path.is_file():
                return {}
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, int(limit)):]
        buckets: dict[str, list[float]] = {}
        for line in lines:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            k = str(obj.get("kind") or "")
            try:
                v = float(obj.get("ms"))
            except (TypeError, ValueError):
                continue
            if k:
                buckets.setdefault(k, []).append(v)
        out: dict[str, dict[str, float]] = {}
        for k, vals in buckets.items():
            vals.sort()
            out[k] = {
                "count": float(len(vals)),
                "p50": _percentile(vals, 50.0),
                "p95": _percentile(vals, 95.0),
                "avg": round(sum(vals) / len(vals), 1),
            }
        return out


TELEMETRY = LatencyStore()


def record_metric(kind: str, ms: float, *, meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return TELEMETRY.record(kind, ms, meta=meta)


def latency_summary(limit: int = 200) -> dict[str, dict[str, float]]:
    return TELEMETRY.summary(limit=limit)
