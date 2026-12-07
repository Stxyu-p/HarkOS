"""6-Layer Self-Evolution Engine for hark v3.

Logs tool failures/corrections, learns personal dictionary & aliases with
anti-junk gating, maintains an append-only Evolution Ledger, and verifies
code patches before submitting Tier 4 click-only approvals with 1-click undo.
"""

from __future__ import annotations

import datetime as _dt
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any, Callable, Optional, Sequence
import uuid

from hark_paths import resolve_user_paths


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _default_base_dir() -> Path:
    """Use the same per-user root as config, MCP, and other HARK-owned state."""
    return resolve_user_paths().root


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).casefold()


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class EvolutionEngine:
    """Governed self-evolution store, learner, patch verifier, and rollback manager."""

    def __init__(self, base_dir: Optional[Path] = None, repeat_threshold: int = 2) -> None:
        self.base_dir = Path(base_dir) if base_dir else _default_base_dir()
        self.evo_dir = self.base_dir / "evolution"
        self.incidents_path = self.evo_dir / "incidents.jsonl"
        self.ledger_path = self.evo_dir / "ledger.jsonl"
        self.snapshots_dir = self.evo_dir / "snapshots"
        self.candidates_path = self.evo_dir / "candidates.json"
        self.dictionary_path = self.base_dir / "dictionary.json"
        self.repeat_threshold = max(2, int(repeat_threshold))
        self._lock = threading.Lock()

    def log_incident(self, tool: str, error: str, context: Any = "", *, kind: str = "tool_error") -> dict[str, Any]:
        """Append a structured incident with occurrence count to incidents.jsonl."""
        tool_s, err_s = str(tool or "").strip() or "unknown", str(error or "").strip()[:1000]
        sig = (_norm_key(tool_s), _norm_key(err_s))
        with self._lock:
            prev = max(
                (int(r.get("count") or 1) for r in _read_jsonl(self.incidents_path)
                 if (_norm_key(r.get("tool", "")), _norm_key(r.get("error", ""))) == sig),
                default=0,
            )
            entry = {
                "id": f"inc-{uuid.uuid4().hex[:10]}", "ts": _now_iso(), "tool": tool_s, "error": err_s,
                "context": context if isinstance(context, (dict, list, str, int, float, bool)) else str(context),
                "count": prev + 1, "kind": str(kind or "tool_error"),
            }
            _append_jsonl(self.incidents_path, entry)
        return entry

    def list_incidents(self, limit: int = 50, tool: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = _read_jsonl(self.incidents_path)
        if tool:
            want = _norm_key(tool)
            rows = [r for r in rows if _norm_key(r.get("tool", "")) == want]
        return list(reversed(rows[-max(1, int(limit)) :]))

    def _load_json(self, path: Path, default: dict[str, Any]) -> dict[str, Any]:
        merged = json.loads(json.dumps(default))
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    merged.update(data)
            except (OSError, ValueError):
                pass
        return merged

    def load_dictionary(self) -> dict[str, Any]:
        with self._lock:
            return self._load_json(self.dictionary_path, {"terms": [], "phonetic_map": {}, "aliases": {}})

    def _learn_mapping(self, bucket: str, spoken: str, target: str, explicit_fix: bool) -> dict[str, Any]:
        sp, tg = str(spoken or "").strip(), str(target or "").strip()
        if len(sp) < 2 or not tg or _norm_key(sp) == _norm_key(tg):
            return {"promoted": False, "count": 0, "reason": "invalid_or_junk"}
        cand_key = f"{bucket}:{_norm_key(sp)}->{tg}"
        with self._lock:
            cands = self._load_json(self.candidates_path, {"counts": {}})
            counts = cands.setdefault("counts", {})
            count = int(counts.get(cand_key, 0)) + 1
            counts[cand_key] = count
            _atomic_write_json(self.candidates_path, cands)
            if not explicit_fix and count < self.repeat_threshold:
                return {"promoted": False, "count": count, "reason": "threshold_not_met"}

            dct = self._load_json(self.dictionary_path, {"terms": [], "phonetic_map": {}, "aliases": {}})
            if bucket == "term":
                if tg not in dct["terms"]:
                    dct["terms"].append(tg)
                dct["phonetic_map"][sp] = tg
            else:
                dct["aliases"][sp] = tg
            _atomic_write_json(self.dictionary_path, dct)
            _append_jsonl(self.ledger_path, {
                "entry_id": f"evo-{uuid.uuid4().hex[:10]}", "ts": _now_iso(), "kind": f"dictionary_{bucket}",
                "status": "applied", "spoken": sp, "target": tg, "explicit_fix": bool(explicit_fix), "count": count,
            })
        return {"promoted": True, "count": count, "spoken": sp, "target": tg, "bucket": bucket}

    def learn_dictionary_term(self, spoken: str, canonical: str, *, explicit_fix: bool = False) -> dict[str, Any]:
        """Promote spoken->canonical into dictionary.json on explicit fix or >=2x repetition."""
        res = self._learn_mapping("term", spoken, canonical, explicit_fix=explicit_fix)
        res["canonical"] = res.get("target", canonical)
        return res

    def learn_alias(self, spoken: str, target: str, *, explicit_fix: bool = False) -> dict[str, Any]:
        """Promote spoken->target alias into dictionary.json on explicit fix or >=2x repetition."""
        return self._learn_mapping("alias", spoken, target, explicit_fix=explicit_fix)

    def ledger_entries(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return _read_jsonl(self.ledger_path)[-max(1, int(limit)) :]

    def get_entry(self, entry_id: str) -> Optional[dict[str, Any]]:
        """Return merged latest state for an entry_id from the append-only ledger."""
        with self._lock:
            matched = [r for r in _read_jsonl(self.ledger_path) if r.get("entry_id") == entry_id]
        if not matched:
            return None
        merged: dict[str, Any] = {}
        for r in matched:
            merged.update(r)
        return merged

    def _run_test_cmd(self, test_cmd: str | Sequence[str], cwd: Path, timeout: int) -> tuple[bool, str]:
        try:
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run(
                test_cmd, cwd=str(cwd), shell=isinstance(test_cmd, str), capture_output=True,
                text=True, timeout=timeout, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", env=env,
            )
            return proc.returncode == 0, ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-4000:]
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)

    def propose_code_patch(
        self, incident_id: str, target_file: Path | str, old_text: str, new_text: str,
        test_cmd: str | Sequence[str] = "pytest", *, approval_queue: Any = None,
        cwd: Optional[Path | str] = None, timeout: int = 60,
        test_runner: Optional[Callable[[Path], tuple[bool, str]]] = None,
    ) -> dict[str, Any]:
        """Verify patch via backup + test run; submit Tier 4 click-only approval ONLY if tests pass."""
        target = Path(target_file).resolve()
        if not target.is_file():
            raise FileNotFoundError(f"Target file not found: {target}")
        orig_text = target.read_text(encoding="utf-8")
        if not old_text or old_text not in orig_text:
            raise ValueError("old_text not found in target_file")
        patched_text = orig_text.replace(old_text, new_text, 1)
        diff_str = "".join(difflib.unified_diff(
            orig_text.splitlines(keepends=True), patched_text.splitlines(keepends=True),
            fromfile=f"a/{target.name}", tofile=f"b/{target.name}",
        ))
        entry_id = f"evo-{uuid.uuid4().hex[:10]}"
        snap_dir = self.snapshots_dir / entry_id
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_path, patch_path = snap_dir / f"{target.name}.orig.bak", snap_dir / f"{target.name}.patched"

        with self._lock:
            shutil.copy2(target, snap_path)
            patch_path.write_text(patched_text, encoding="utf-8")
            _append_jsonl(self.ledger_path, {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch", "incident_id": str(incident_id or ""),
                "status": "proposed", "target_file": str(target), "diff": diff_str,
                "snapshot_path": str(snap_path), "patch_path": str(patch_path),
                "test_cmd": test_cmd if isinstance(test_cmd, str) else list(test_cmd),
            })

            orig_bytes = snap_path.read_bytes()
            tmp_v = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:6]}.verify")
            try:
                tmp_v.write_text(patched_text, encoding="utf-8")
                os.replace(tmp_v, target)
                passed, output = test_runner(target) if test_runner else self._run_test_cmd(
                    test_cmd, Path(cwd).resolve() if cwd else target.parent, timeout
                )
            finally:
                tmp_r = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:6]}.restore")
                tmp_r.write_bytes(orig_bytes)
                os.replace(tmp_r, target)
                tmp_v.unlink(missing_ok=True)

            if not passed:
                rec = {
                    "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch", "incident_id": str(incident_id or ""),
                    "status": "rejected", "target_file": str(target), "diff": diff_str, "test_passed": False,
                    "test_output": output, "snapshot_path": str(snap_path), "approval_id": None,
                }
                _append_jsonl(self.ledger_path, rec)
                return rec

            approval_id: Optional[str] = None
            if approval_queue is not None:
                item = approval_queue.propose(
                    action="dev_evolution_patch", summary=f"Apply verified evolution patch to {target.name}",
                    detail=diff_str, tier=4,
                    payload={"entry_id": entry_id, "incident_id": str(incident_id or ""), "target_file": str(target),
                             "diff": diff_str, "test_output": output[:1200], "click_only": True},
                )
                approval_id = str(item.get("id") if isinstance(item, dict) else getattr(item, "id", ""))

            rec = {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch", "incident_id": str(incident_id or ""),
                "status": "verified", "target_file": str(target), "diff": diff_str, "test_passed": True,
                "test_output": output, "snapshot_path": str(snap_path), "patch_path": str(patch_path),
                "tier": 4, "click_only": True, "approval_id": approval_id,
            }
            _append_jsonl(self.ledger_path, rec)
            return rec

    def apply_evolution(self, entry_id: str, *, approved_source: str = "ui_click") -> dict[str, Any]:
        """Apply a verified code patch after explicit Tier 4 UI click approval."""
        if approved_source != "ui_click":
            raise PermissionError("Tier 4 dev evolution patches require explicit UI click approval.")
        entry = self.get_entry(entry_id)
        if not entry:
            raise KeyError(f"Unknown evolution entry '{entry_id}'")
        if entry.get("status") != "verified":
            raise ValueError(f"Entry '{entry_id}' is '{entry.get('status')}', expected 'verified'")
        target, patch_path, snap_path = Path(entry["target_file"]), Path(entry["patch_path"]), Path(entry["snapshot_path"])
        with self._lock:
            shutil.copy2(target, snap_path)
            tmp = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:6]}.apply")
            shutil.copy2(patch_path, tmp)
            os.replace(tmp, target)
            rec = {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch", "status": "applied",
                "target_file": str(target), "snapshot_path": str(snap_path), "approved_source": approved_source,
            }
            _append_jsonl(self.ledger_path, rec)
        return rec

    def rollback_evolution(self, entry_id: str) -> dict[str, Any]:
        """Atomically revert an applied evolution patch back to its pre-patch snapshot."""
        entry = self.get_entry(entry_id)
        if not entry:
            return {"ok": False, "error": f"Unknown evolution entry '{entry_id}'"}
        snap, target = Path(str(entry.get("snapshot_path") or "")), Path(str(entry.get("target_file") or ""))
        if not snap.is_file() or not target.parent.exists():
            return {"ok": False, "error": f"Snapshot missing for '{entry_id}'"}
        with self._lock:
            tmp = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:6]}.undo")
            shutil.copy2(snap, tmp)
            os.replace(tmp, target)
            _append_jsonl(self.ledger_path, {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch",
                "status": "rolled_back", "target_file": str(target), "snapshot_path": str(snap),
            })
        return {"ok": True, "entry_id": entry_id, "restored": str(target), "status": "rolled_back"}
