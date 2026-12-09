"""Unified Reusable Forge Store (<hark_user_root>/forge/).

Manages atomic CRUD, immutable version snapshots, starter seeding, CSS selector validation,
health telemetry, stale prune candidates, and automatic rollback after 2 consecutive failures.
"""

from __future__ import annotations

import copy
import datetime as _dt
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, Optional
import uuid

from hark.core.paths import resolve_user_paths

VALID_KINDS: tuple[str, ...] = ("routine", "script", "adapter", "widget")
_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_CSS_FORBIDDEN_RE = re.compile(
    r"[<>{};`\r\n]|(?:javascript|vbscript)\s*:|\burl\s*\(|\bexpression\s*\(",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def validate_css_selector(selector: str) -> tuple[bool, str]:
    """Allow safe CSS selectors (incl. attribute selectors), strictly reject JS/CSS injection."""
    sel = str(selector or "").strip()
    if not sel or len(sel) > 240:
        return False, "CSS selector must be 1-240 characters."
    if _CSS_FORBIDDEN_RE.search(sel):
        return False, f"Unsafe CSS selector rejected: {sel[:60]}"
    # Allow quotes ONLY inside balanced [...] attribute clauses
    in_bracket = 0
    for ch in sel:
        if ch == "[":
            in_bracket += 1
        elif ch == "]":
            in_bracket -= 1
            if in_bracket < 0:
                return False, "Unbalanced brackets in CSS selector."
        elif ch in ('"', "'") and in_bracket == 0:
            return False, "Quotes outside attribute clauses are not allowed in CSS selectors."
    if in_bracket != 0:
        return False, "Unclosed attribute bracket in CSS selector."
    return True, ""


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _starter_items() -> list[dict[str, Any]]:
    now = _now_iso()
    return [
        # 6 Starter Visual Widgets (zero <script>, pure escaped CSS + inline animated SVG)
        {
            "id": "diagram", "kind": "widget", "name": "Flow Diagram",
            "description": "Clean node-and-arrow SVG architecture or workflow diagram.",
            "triggers": ["diagram", "flowchart", "แผนภาพ", "ไดอะแกรม", "โครงสร้าง"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {"renderer": "diagram"},
            "smoke_input": {"title": "Pipeline", "nodes": ["Voice", "Forge", "Result"]},
            "updated_at": now,
        },
        {
            "id": "compare_table", "kind": "widget", "name": "Comparison Table",
            "description": "Side-by-side structured comparison table.",
            "triggers": ["compare", "comparison", "vs", "เปรียบเทียบ", "เทียบ"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {"renderer": "compare_table"},
            "smoke_input": {"title": "Options", "columns": ["Option", "Pros"], "rows": [["A", "Fast"], ["B", "Deep"]]},
            "updated_at": now,
        },
        {
            "id": "chart", "kind": "widget", "name": "Metrics Bar Chart",
            "description": "Clean SVG horizontal bar chart for benchmarks and numbers.",
            "triggers": ["chart", "graph", "กราฟ", "สถิติ", "ตัวเลข"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {"renderer": "chart"},
            "smoke_input": {"title": "Benchmark", "bars": [{"label": "Wave 1", "value": 90}]},
            "updated_at": now,
        },
        {
            "id": "step_guide", "kind": "widget", "name": "Step Guide",
            "description": "Numbered checklist or execution steps with status badges.",
            "triggers": ["steps", "checklist", "ขั้นตอน", "ลิสต์งาน"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {"renderer": "step_guide"},
            "smoke_input": {"title": "Plan", "steps": [{"title": "Verify", "status": "done"}]},
            "updated_at": now,
        },
        {
            "id": "code_diff", "kind": "widget", "name": "Code Diff Card",
            "description": "Side-by-side before/after code change card.",
            "triggers": ["diff", "code diff", "เปรียบเทียบโค้ด", "แก้โค้ด"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {"renderer": "code_diff"},
            "smoke_input": {"title": "Patch", "before": "x = 1", "after": "x = 2"},
            "updated_at": now,
        },
        {
            "id": "animated_scene", "kind": "widget", "name": "Animated SVG Scene",
            "description": "Lightweight CSS @keyframes inline SVG visual explainer.",
            "triggers": ["animate", "scene", "visual", "ภาพประกอบ", "อนิเมชัน"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {"renderer": "animated_scene"},
            "smoke_input": {"title": "Orbit", "subtitle": "Live loop"},
            "updated_at": now,
        },
        # 2 Starter Site Adapters for bsk_driver
        {
            "id": "youtube_media", "kind": "adapter", "name": "YouTube Live Media Adapter",
            "description": "DOM selectors for same-tab YouTube / YouTube Music playback and track picking.",
            "triggers": ["youtube", "youtube adapter", "ยูทูป"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {
                "site": "youtube",
                "url_patterns": ["youtube.com", "youtu.be", "music.youtube.com"],
                "selectors": {
                    "list_tracks": 'a#video-title, ytd-compact-video-renderer a#thumbnail',
                    "pick_track": 'a#video-title, ytd-compact-video-renderer a#video-title',
                    "next_button": '.ytp-next-button',
                    "prev_button": '.ytp-prev-button',
                },
            },
            "smoke_input": {},
            "updated_at": now,
        },
        {
            "id": "spotify_media", "kind": "adapter", "name": "Spotify Web Media Adapter",
            "description": "DOM selectors for same-tab Spotify Web playback and tracklist control.",
            "triggers": ["spotify", "spotify adapter", "สปอติฟาย"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {
                "site": "spotify",
                "url_patterns": ["open.spotify.com"],
                "selectors": {
                    "list_tracks": '[data-testid="tracklist-row"]',
                    "pick_track": '[data-testid="tracklist-row"] button',
                    "next_button": '[data-testid="control-button-skip-forward"]',
                    "prev_button": '[data-testid="control-button-skip-back"]',
                },
            },
            "smoke_input": {},
            "updated_at": now,
        },
        # 2 Starter Voice Routines
        {
            "id": "work_mode", "kind": "routine", "name": "Work Mode",
            "description": "Open VS Code and inspect active desktop context for coding.",
            "triggers": ["โหมดทำงาน", "work mode", "เริ่มทำงาน", "coding mode"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {
                "steps": [
                    {"tool": "act", "args": {"action": "open", "kind": "app", "target": "vscode"}},
                    {"tool": "screen", "args": {"action": "window"}},
                ],
            },
            "smoke_input": {},
            "updated_at": now,
        },
        {
            "id": "morning_brief", "kind": "routine", "name": "Morning Brief",
            "description": "Check current time, active window, and recall recent memory highlights.",
            "triggers": ["สรุปเช้านี้", "morning brief", "เช็กงานเช้านี้"],
            "version": 1, "builtin": True, "mutating": False, "tier": 0,
            "spec": {
                "steps": [
                    {"tool": "screen", "args": {"action": "time"}},
                    {"tool": "recall_memory", "args": {"query": "recent goals decisions"}},
                ],
            },
            "smoke_input": {},
            "updated_at": now,
        },
    ]


class ForgeStore:
    """Thread-safe, atomic, versioned user-space Forge store."""

    def __init__(self, base_dir: Optional[Path] = None, *, seed: bool = True) -> None:
        self._base_override = Path(base_dir) if base_dir is not None else None
        self._lock = threading.Lock()
        self._seeded_roots: set[str] = set()
        if seed:
            self.seed_starters()

    @property
    def root(self) -> Path:
        return self._base_override if self._base_override is not None else (resolve_user_paths().root / "forge")

    @property
    def items_dir(self) -> Path:
        return self.root / "items"

    @property
    def snapshots_dir(self) -> Path:
        return self.root / "snapshots"

    @property
    def registry_path(self) -> Path:
        return self.root / "registry.json"

    @property
    def health_path(self) -> Path:
        return self.root / "health.json"

    def _load_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return copy.deepcopy(default)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return copy.deepcopy(default)

    def _ensure_seeded(self) -> None:
        key = str(self.root)
        if key in self._seeded_roots and self.registry_path.is_file():
            return
        self.seed_starters()

    def seed_starters(self) -> int:
        """Idempotently seed starter widgets, adapters, and routines without overwriting user edits."""
        added = 0
        with self._lock:
            reg = self._load_json(self.registry_path, {"items": {}})
            index = reg.setdefault("items", {})
            for item in _starter_items():
                iid = item["id"]
                item_path = self.items_dir / f"{iid}.json"
                if not item_path.is_file():
                    _atomic_write_json(item_path, item)
                    index[iid] = self._index_entry(item)
                    added += 1
                elif iid not in index:
                    loaded = self._load_json(item_path, item)
                    index[iid] = self._index_entry(loaded)
            if added or not self.registry_path.is_file():
                _atomic_write_json(self.registry_path, reg)
            self._seeded_roots.add(str(self.root))
        return added

    @staticmethod
    def _index_entry(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item["id"],
            "kind": item["kind"],
            "name": item.get("name", item["id"]),
            "description": item.get("description", ""),
            "triggers": list(item.get("triggers") or []),
            "version": int(item.get("version") or 1),
            "builtin": bool(item.get("builtin", False)),
            "mutating": bool(item.get("mutating", False)),
            "tier": int(item.get("tier") or 0),
            "updated_at": item.get("updated_at") or _now_iso(),
        }

    def list_items(self, kind: Optional[str] = None) -> list[dict[str, Any]]:
        self._ensure_seeded()
        with self._lock:
            reg = self._load_json(self.registry_path, {"items": {}})
            health = self._load_json(self.health_path, {})
            out: list[dict[str, Any]] = []
            for iid in sorted((reg.get("items") or {}).keys()):
                item = self._load_json(self.items_dir / f"{iid}.json", None)
                if not isinstance(item, dict):
                    continue
                if kind and item.get("kind") != kind:
                    continue
                item["health"] = self._format_health(health.get(iid))
                out.append(item)
            return out

    def get_item(self, item_id: str) -> Optional[dict[str, Any]]:
        self._ensure_seeded()
        iid = str(item_id or "").strip().lower()
        if not _SAFE_ID_RE.match(iid):
            return None
        with self._lock:
            item = self._load_json(self.items_dir / f"{iid}.json", None)
            if not isinstance(item, dict):
                return None
            health = self._load_json(self.health_path, {})
            item["health"] = self._format_health(health.get(iid))
            return item

    def get_adapter(self, site: str) -> Optional[dict[str, Any]]:
        s = str(site or "").strip().lower()
        if not s:
            return None
        for item in self.list_items(kind="adapter"):
            spec = item.get("spec") if isinstance(item.get("spec"), dict) else {}
            if str(spec.get("site") or "").lower() == s or item.get("id") == f"{s}_media":
                return item
        return None

    def list_snapshots(self, item_id: str) -> list[int]:
        iid = str(item_id or "").strip().lower()
        if not _SAFE_ID_RE.match(iid):
            return []
        snap_dir = self.snapshots_dir / iid
        if not snap_dir.is_dir():
            return []
        vers: list[int] = []
        for p in snap_dir.glob("v*.json"):
            m = re.fullmatch(r"v(\d+)\.json", p.name)
            if m:
                vers.append(int(m.group(1)))
        return sorted(vers)

    def upsert_item(self, raw_item: dict[str, Any]) -> dict[str, Any]:
        self._ensure_seeded()
        iid = str(raw_item.get("id") or "").strip().lower()
        if not _SAFE_ID_RE.match(iid):
            raise ValueError(f"Invalid Forge item id '{iid}'. Use 2-64 lowercase alnum/underscore/hyphen chars.")
        kind = str(raw_item.get("kind") or "").strip().lower()
        if kind not in VALID_KINDS:
            raise ValueError(f"Invalid Forge kind '{kind}'. Must be one of {', '.join(VALID_KINDS)}.")

        if kind == "adapter":
            spec = raw_item.get("spec") if isinstance(raw_item.get("spec"), dict) else {}
            for sk, sv in (spec.get("selectors") or {}).items():
                ok, reason = validate_css_selector(str(sv))
                if not ok:
                    raise ValueError(f"Invalid CSS selector for '{sk}': {reason}")

        with self._lock:
            item_path = self.items_dir / f"{iid}.json"
            existing = self._load_json(item_path, None)
            next_version = 1
            if isinstance(existing, dict):
                old_v = int(existing.get("version") or 1)
                _atomic_write_json(self.snapshots_dir / iid / f"v{old_v}.json", existing)
                next_version = old_v + 1

            clean = {
                "id": iid,
                "kind": kind,
                "name": str(raw_item.get("name") or iid).strip()[:120],
                "description": str(raw_item.get("description") or "").strip()[:400],
                "triggers": [str(t).strip() for t in (raw_item.get("triggers") or []) if str(t).strip()][:20],
                "version": next_version,
                "builtin": bool(raw_item.get("builtin", False)),
                "mutating": bool(raw_item.get("mutating", False)),
                "tier": int(raw_item.get("tier") or (4 if kind == "script" else 0)),
                "spec": copy.deepcopy(raw_item.get("spec") if isinstance(raw_item.get("spec"), dict) else {}),
                "smoke_input": copy.deepcopy(raw_item.get("smoke_input") if isinstance(raw_item.get("smoke_input"), dict) else {}),
                "updated_at": _now_iso(),
            }
            _atomic_write_json(item_path, clean)
            reg = self._load_json(self.registry_path, {"items": {}})
            reg.setdefault("items", {})[iid] = self._index_entry(clean)
            _atomic_write_json(self.registry_path, reg)
            return copy.deepcopy(clean)

    def rollback_item(self, item_id: str, *, version: Optional[int] = None) -> dict[str, Any]:
        self._ensure_seeded()
        iid = str(item_id or "").strip().lower()
        if not _SAFE_ID_RE.match(iid):
            raise ValueError(f"Invalid Forge item id '{iid}'.")
        with self._lock:
            vers = self.list_snapshots(iid)
            if not vers:
                raise FileNotFoundError(f"No snapshot history available for '{iid}'.")
            target_v = int(version) if version is not None and int(version) in vers else vers[-1]
            snap_path = self.snapshots_dir / iid / f"v{target_v}.json"
            restored = self._load_json(snap_path, None)
            if not isinstance(restored, dict):
                raise FileNotFoundError(f"Snapshot v{target_v} for '{iid}' is corrupted.")
            _atomic_write_json(self.items_dir / f"{iid}.json", restored)
            reg = self._load_json(self.registry_path, {"items": {}})
            reg.setdefault("items", {})[iid] = self._index_entry(restored)
            _atomic_write_json(self.registry_path, reg)
            health = self._load_json(self.health_path, {})
            hrow = health.setdefault(iid, {})
            hrow["consecutive_failures"] = 0
            hrow["last_rollback_at"] = _now_iso()
            _atomic_write_json(self.health_path, health)
            return {"status": "rolled_back", "id": iid, "restored_version": target_v, "item": restored}

    def delete_item(self, item_id: str) -> dict[str, Any]:
        self._ensure_seeded()
        iid = str(item_id or "").strip().lower()
        if not _SAFE_ID_RE.match(iid):
            raise ValueError(f"Invalid Forge item id '{iid}'.")
        with self._lock:
            item_path = self.items_dir / f"{iid}.json"
            if not item_path.is_file():
                raise FileNotFoundError(f"Forge item '{iid}' not found.")
            item_path.unlink(missing_ok=True)
            reg = self._load_json(self.registry_path, {"items": {}})
            (reg.get("items") or {}).pop(iid, None)
            _atomic_write_json(self.registry_path, reg)
            return {"status": "deleted", "id": iid}

    @staticmethod
    def _format_health(row: Optional[dict[str, Any]]) -> dict[str, Any]:
        r = row if isinstance(row, dict) else {}
        runs = int(r.get("runs") or 0)
        ok = int(r.get("successes") or 0)
        rate = round(ok / runs, 3) if runs else 1.0
        return {
            "runs": runs,
            "successes": ok,
            "success_rate": rate,
            "consecutive_failures": int(r.get("consecutive_failures") or 0),
            "avg_ms": round(float(r.get("avg_ms") or 0.0), 1),
            "corrections": int(r.get("corrections") or 0),
            "last_used_at": str(r.get("last_used_at") or ""),
            "last_error": str(r.get("last_error") or ""),
        }

    def record_run(self, item_id: str, *, ok: bool, elapsed_ms: float = 0.0, error: str = "") -> dict[str, Any]:
        self._ensure_seeded()
        iid = str(item_id or "").strip().lower()
        should_rollback = False
        with self._lock:
            health = self._load_json(self.health_path, {})
            row = health.setdefault(iid, {
                "runs": 0, "successes": 0, "consecutive_failures": 0,
                "avg_ms": 0.0, "corrections": 0, "last_used_at": "", "last_error": "",
            })
            runs = int(row.get("runs") or 0) + 1
            prev_avg = float(row.get("avg_ms") or 0.0)
            row["runs"] = runs
            row["avg_ms"] = round(((prev_avg * (runs - 1)) + float(elapsed_ms or 0.0)) / runs, 1)
            row["last_used_at"] = _now_iso()
            if ok:
                row["successes"] = int(row.get("successes") or 0) + 1
                row["consecutive_failures"] = 0
                row["last_error"] = ""
            else:
                row["consecutive_failures"] = int(row.get("consecutive_failures") or 0) + 1
                row["last_error"] = str(error or "")[:240]
                if row["consecutive_failures"] >= 2 and self.list_snapshots(iid):
                    should_rollback = True
            _atomic_write_json(self.health_path, health)
            formatted = self._format_health(row)

        if should_rollback:
            rb = self.rollback_item(iid)
            return {"rolled_back": True, "restored_version": rb["restored_version"], "health": formatted}
        return {"rolled_back": False, "restored_version": None, "health": formatted}

    def prune_candidates(self, stale_days: int = 14) -> list[dict[str, Any]]:
        cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=max(1, int(stale_days)))
        cands: list[dict[str, Any]] = []
        for item in self.list_items():
            if item.get("builtin"):
                continue
            h = item.get("health") or {}
            runs = int(h.get("runs") or 0)
            rate = float(h.get("success_rate") or 1.0)
            if runs >= 3 and rate < 0.5:
                cands.append({"id": item["id"], "kind": item["kind"], "reason": f"low_success_rate ({rate:.0%})"})
                continue
            ts = str(h.get("last_used_at") or item.get("updated_at") or "")
            if ts and runs == 0:
                try:
                    dt = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    if dt < cutoff:
                        cands.append({"id": item["id"], "kind": item["kind"], "reason": f"unused>{stale_days}d"})
                except ValueError:
                    pass
        return cands


FORGE_STORE = ForgeStore(seed=False)
