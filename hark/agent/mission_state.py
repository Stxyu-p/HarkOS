"""Mission state model, write-ahead snapshot rollback, and SQLite mission journal."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import os
import queue
import shutil
import sqlite3
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from hark.core.paths import resolve_user_paths


class MissionState(str, Enum):
    QUEUED, PLANNING, EXECUTING = "queued", "planning", "executing"
    WAITING_APPROVAL, PAUSED_HUMAN, VERIFYING = "waiting_approval", "paused_human", "verifying"
    DONE, FAILED, CANCELLED, INTERRUPTED = "done", "failed", "cancelled", "interrupted"


TERMINAL_STATES = frozenset({
    MissionState.DONE, MissionState.FAILED, MissionState.CANCELLED, MissionState.INTERRUPTED,
})
_PERSIST_OUTPUT_CHARS = 2000


def _persist_step(step: dict[str, Any]) -> dict[str, Any]:
    """Clip a step's args/output before storage so large snapshots aren't rewritten repeatedly."""
    out = dict(step)
    for key in ("args", "output"):
        val = out.get(key)
        if isinstance(val, (dict, list)):
            text = json.dumps(val, ensure_ascii=False, default=str)
            if len(text) > _PERSIST_OUTPUT_CHARS:
                out[key] = {"_clipped": text[:_PERSIST_OUTPUT_CHARS], "_chars": len(text)}
        elif isinstance(val, str) and len(val) > _PERSIST_OUTPUT_CHARS:
            out[key] = val[:_PERSIST_OUTPUT_CHARS] + f"…[{len(val)} chars]"
    return out


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_digest(value: Any) -> str:
    """Stable digest for invocation correlation without storing raw arguments or output."""
    try:
        raw = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        )
    except Exception:
        raw = repr(value)
    return _sha256(raw.encode("utf-8", "replace"))


def _verification_status(output: Any) -> str:
    """Keep command acknowledgement separate from independently confirmed effects."""
    if not isinstance(output, dict) or not isinstance(output.get("verification"), dict):
        return "not_provided"
    verification = output["verification"]
    ok = verification.get("ok")
    if ok is False:
        return "failed"
    if verification.get("effect_confirmed") is False and verification.get("command_completed") is True:
        return "unverified"
    if ok is True or verification.get("effect_confirmed") is True:
        return "passed"
    if verification.get("verification_level") in {"precondition_rejected", "validation_rejected"}:
        return "failed"
    if verification.get("command_completed") is True or output.get("outcome") in {
        "unknown", "command_completed_unverified",
    }:
        return "unverified"
    return "unverified"


def _default_hark_home() -> Path:
    """Keep mission journals and snapshots inside the active HARK user-data root."""
    return resolve_user_paths().root


def _default_snapshot_root() -> Path:
    return _default_hark_home() / "snapshots"


def _atomic_write(path: Path, payload: bytes) -> None:
    """Durably replace one file before a side effect is allowed to proceed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:10]}.tmp")
    try:
        try:
            tmp.touch(mode=0o600, exist_ok=False)
            tmp.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        with tmp.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            fd = os.open(str(path.parent), flags)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


class MissionSnapshot:
    """Write-ahead, manifest-backed backups for every candidate file a mission may edit."""

    MANIFEST_VERSION = 1

    def __init__(self, mission_id: str, snapshot_root: Optional[Path] = None) -> None:
        self.mission_id = mission_id
        self.dir = (Path(snapshot_root) if snapshot_root else _default_snapshot_root()) / mission_id
        self.manifest_path = self.dir / "manifest.json"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.dir.chmod(stat.S_IRWXU)
        except OSError:
            pass
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._committed: set[str] = set()
        self.load_error = ""
        self._load_manifest()
        self._committed = set(self._entries.keys())

    def _load_manifest(self) -> None:
        if not self.manifest_path.is_file():
            return
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != self.MANIFEST_VERSION:
                raise ValueError("unsupported snapshot manifest version")
            if data.get("mission_id") != self.mission_id:
                raise ValueError("snapshot manifest mission ID mismatch")
            rows = data.get("entries")
            if not isinstance(rows, list):
                raise ValueError("snapshot manifest entries must be a list")
            root = self.dir.resolve()
            loaded: dict[str, dict[str, Any]] = {}
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("invalid snapshot entry")
                key = str(row.get("path") or "")
                if not key or key in loaded:
                    raise ValueError("empty or duplicate snapshot path")
                existed = bool(row.get("existed"))
                backup_rel = row.get("backup_path")
                if existed:
                    if not isinstance(backup_rel, str) or not backup_rel:
                        raise ValueError(f"missing backup reference for {key}")
                    backup = (root / backup_rel).resolve()
                    if root not in backup.parents:
                        raise ValueError(f"backup path escapes snapshot directory for {key}")
                elif backup_rel not in (None, ""):
                    raise ValueError(f"unexpected backup reference for new file {key}")
                loaded[key] = {
                    "path": key,
                    "existed": existed,
                    "backup_path": backup_rel or None,
                    "sha256": str(row.get("sha256") or ""),
                }
            self._entries = loaded
        except Exception as exc:
            self.load_error = f"Snapshot manifest is unreadable: {exc}"

    def _manifest_payload(self, entries: dict[str, dict[str, Any]]) -> bytes:
        data = {
            "version": self.MANIFEST_VERSION,
            "mission_id": self.mission_id,
            "entries": list(entries.values()),
        }
        return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    def _write_manifest_locked(self, entries: dict[str, dict[str, Any]]) -> None:
        _atomic_write(self.manifest_path, self._manifest_payload(entries))

    def capture_pre_state(self, path: Path | str) -> dict[str, Any]:
        p = Path(path).resolve()
        if p.is_file():
            raw = p.read_bytes()
            return {"path": str(p), "existed": True, "bytes": raw, "sha256": _sha256(raw)}
        return {"path": str(p), "existed": False, "bytes": None, "sha256": ""}

    def prepare_pre_state(self, pre_state: dict[str, Any]) -> None:
        """Persist the original bytes and manifest before invoking a mutating tool."""
        raw_path = str(pre_state.get("path") or "")
        if not raw_path:
            raise ValueError("snapshot pre-state is missing a path")
        p = Path(raw_path).resolve()
        key = str(p)
        with self._lock:
            if self.load_error:
                raise RuntimeError(self.load_error)
            if key in self._entries:
                return
            existed = bool(pre_state.get("existed"))
            backup_rel: Optional[str] = None
            digest = str(pre_state.get("sha256") or "")
            if existed:
                raw = pre_state.get("bytes")
                if not isinstance(raw, bytes):
                    raise ValueError(f"snapshot bytes are missing for {key}")
                actual_digest = _sha256(raw)
                if digest and digest != actual_digest:
                    raise ValueError(f"snapshot checksum mismatch before write for {key}")
                digest = actual_digest
                backup_rel = f"{len(self._entries):03d}_{_sha256(key.encode('utf-8'))[:12]}.bak"
                _atomic_write(self.dir / backup_rel, raw)
            entry = {
                "path": key,
                "existed": existed,
                "backup_path": backup_rel,
                "sha256": digest,
            }
            candidate = dict(self._entries)
            candidate[key] = entry
            self._write_manifest_locked(candidate)
            self._entries = candidate

    def record_file(self, path: Path | str, pre_state: Optional[dict[str, Any]] = None) -> None:
        """Compatibility wrapper; callers that mutate files should prepare before the action."""
        self.prepare_pre_state(pre_state or self.capture_pre_state(path))

    def commit_if_changed(self, pre_state: dict[str, Any]) -> bool:
        p = Path(pre_state["path"])
        now_exists = p.is_file()
        changed = (bool(pre_state["existed"]) != now_exists) or (
            now_exists and _sha256(p.read_bytes()) != str(pre_state.get("sha256") or "")
        )
        key = str(p.resolve())
        if changed:
            self.prepare_pre_state(pre_state)
            with self._lock:
                self._committed.add(key)
        else:
            with self._lock:
                if key in self._entries and key not in self._committed:
                    candidate = dict(self._entries)
                    candidate.pop(key, None)
                    self._write_manifest_locked(candidate)
                    self._entries = candidate
        return changed

    @property
    def files_touched(self) -> list[str]:
        with self._lock:
            return list(self._entries.keys())

    def rollback(self) -> dict[str, Any]:
        """Verify every backup before beginning restoration; report any restore failures."""
        reverted, deleted, errors = [], [], []
        with self._lock:
            if self.load_error:
                return {"ok": False, "error": self.load_error, "reverted": [], "deleted": [], "errors": [self.load_error]}
            items = list(self._entries.values())
            root = self.dir.resolve()
            for item in items:
                if not item["existed"]:
                    continue
                rel = item.get("backup_path")
                if not rel:
                    errors.append(f"{item['path']}: backup reference missing")
                    continue
                backup = (root / str(rel)).resolve()
                if root not in backup.parents or not backup.is_file():
                    errors.append(f"{item['path']}: backup missing or outside snapshot directory")
                    continue
                try:
                    digest = _sha256(backup.read_bytes())
                    if digest != item.get("sha256"):
                        errors.append(f"{item['path']}: backup checksum mismatch")
                except OSError as exc:
                    errors.append(f"{item['path']}: cannot read backup: {exc}")
            if errors:
                return {"ok": False, "error": "Snapshot integrity check failed", "reverted": [], "deleted": [], "errors": errors}

            for item in reversed(items):
                target = Path(item["path"])
                try:
                    if item["existed"]:
                        backup = root / str(item["backup_path"])
                        target.parent.mkdir(parents=True, exist_ok=True)
                        tmp = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:6]}.rollback")
                        shutil.copy2(backup, tmp)
                        os.replace(tmp, target)
                        reverted.append(str(target))
                    elif target.exists():
                        target.unlink()
                        deleted.append(str(target))
                except OSError as exc:
                    errors.append(f"{target}: {exc}")
            return {"ok": not errors, "reverted": reverted, "deleted": deleted, "errors": errors}


@dataclass
class MissionRecord:
    id: str
    goal: str
    state: MissionState = MissionState.QUEUED
    steps: list[dict[str, Any]] = field(default_factory=list)
    tool_invocations: list[dict[str, Any]] = field(default_factory=list)
    result: str = ""
    error: str = ""
    playbook: str = ""
    pending_approval: Optional[dict[str, Any]] = None
    steering_notes: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    snapshot: MissionSnapshot = field(default_factory=lambda: MissionSnapshot("unset"))
    _steering_q: queue.Queue = field(default_factory=queue.Queue, repr=False)
    _resume_ev: threading.Event = field(default_factory=threading.Event, repr=False)
    _done_ev: threading.Event = field(default_factory=threading.Event, repr=False)
    _resume_decision: dict[str, Any] = field(default_factory=dict, repr=False)
    _cancel_flag: bool = field(default=False, repr=False)
    _approval_queue: Any = field(default=None, repr=False)
    _state_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    agent_id: str = "generalist"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "goal": self.goal, "agent_id": self.agent_id,
            "state": self.state.value, "steps": list(self.steps),
            "tool_invocations": [dict(item) for item in self.tool_invocations],
            "result": self.result, "error": self.error, "playbook_loaded": bool(self.playbook),
            "pending_approval": self.pending_approval, "files_touched": self.snapshot.files_touched,
            "steering_notes": list(self.steering_notes), "cancel_requested": self._cancel_flag,
            "created_at": self.created_at, "updated_at": self.updated_at,
        }


class MissionJournal:
    """SQLite-backed durable store for Mission records (never stores executable callables)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            conn = sqlite3.connect(str(self.path), timeout=10.0)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=10000")
                self._secure_files()
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS missions ("
                    "mission_id TEXT PRIMARY KEY, created_at REAL NOT NULL, "
                    "updated_at REAL NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL)"
                )
                conn.execute("PRAGMA user_version=1")
                conn.commit()
            finally:
                conn.close()
        try:
            self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass

    def _secure_files(self) -> None:
        for candidate in (self.path, Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")):
            try:
                if candidate.exists():
                    candidate.chmod(stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass

    @staticmethod
    def _payload(rec: MissionRecord) -> dict[str, Any]:
        return {
            "id": rec.id,
            "goal": rec.goal,
            "agent_id": rec.agent_id,
            "state": rec.state.value,
            "steps": [_persist_step(s) for s in rec.steps],
            "tool_invocations": rec.tool_invocations,
            "result": rec.result,
            "error": rec.error,
            "playbook": rec.playbook,
            "pending_approval": rec.pending_approval,
            "steering_notes": rec.steering_notes,
            "created_at": rec.created_at,
            "updated_at": rec.updated_at,
            "cancel_requested": rec._cancel_flag,
        }

    def save(self, rec: MissionRecord) -> None:
        payload = json.dumps(self._payload(rec), ensure_ascii=False, default=str, separators=(",", ":"))
        with self._lock:
            conn = sqlite3.connect(str(self.path), timeout=10.0)
            try:
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=10000")
                self._secure_files()
                with conn:
                    conn.execute(
                        "INSERT INTO missions(mission_id, created_at, updated_at, state, payload) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(mission_id) DO UPDATE SET "
                        "created_at=excluded.created_at, updated_at=excluded.updated_at, "
                        "state=excluded.state, payload=excluded.payload",
                        (rec.id, rec.created_at, rec.updated_at, rec.state.value, payload),
                    )
                self._secure_files()
            finally:
                conn.close()

    def load_all(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = sqlite3.connect(str(self.path), timeout=10.0)
            try:
                rows = conn.execute(
                    "SELECT mission_id, created_at, updated_at, state, payload "
                    "FROM missions ORDER BY created_at"
                ).fetchall()
            finally:
                conn.close()
        records: list[dict[str, Any]] = []
        for mission_id, created_at, updated_at, state, raw in rows:
            try:
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError("payload is not an object")
            except Exception as exc:
                payload = {
                    "id": mission_id,
                    "goal": "",
                    "state": MissionState.INTERRUPTED.value,
                    "error": f"Mission journal record is corrupt: {exc}",
                    "created_at": created_at,
                    "updated_at": updated_at,
                }
            payload.setdefault("id", mission_id)
            payload.setdefault("created_at", created_at)
            payload.setdefault("updated_at", updated_at)
            payload.setdefault("state", state)
            records.append(payload)
        return records
