"""6-Layer Self-Evolution Engine for hark v3.

Logs tool failures/corrections, learns personal dictionary & aliases with
anti-junk gating, maintains an append-only Evolution Ledger, and verifies
code patches before submitting Tier 4 click-only approvals with 1-click undo.
"""

from __future__ import annotations

import datetime as _dt
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import tempfile
import threading
from typing import Any, Callable, Optional, Sequence
import uuid

from hark.core.paths import resolve_user_paths


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _default_base_dir() -> Path:
    """Use the same per-user root as config, MCP, and other HARK-owned state."""
    return resolve_user_paths().root


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).casefold()


_SECRET_FIELD_RE = re.compile(
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|auth(?:orization)?|"
    r"password|passwd|secret|credential|cookie|session[_-]?id|private[_-]?key)",
    re.IGNORECASE,
)
_SECRET_ASSIGNMENT_RE = re.compile(
    r"""(?i)\b([\w.-]*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|authorization|password|passwd|secret|credential|cookie|session[_-]?id|private[_-]?key)[\w.-]*)\b(\s*[:=]\s*)(["'])(.*?)\3"""
)
_SECRET_BARE_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([\w.-]*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|authorization|password|passwd|secret|credential|cookie|session[_-]?id|private[_-]?key)[\w.-]*)\b(\s*[:=]\s*)[^\s,;&]+"
)


def _redact_text(value: Any, limit: int = 1000) -> str:
    """Remove common credential forms and home-directory usernames from persisted text."""
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
        "[REDACTED PRIVATE KEY]", text, flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]", text)
    text = re.sub(
        r"(?i)([?&](?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret)=)[^&\s]+",
        r"\1[REDACTED]", text,
    )
    text = _SECRET_ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
    text = _SECRET_BARE_ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
    text = re.sub(r"\bAIza[0-9A-Za-z_-]{20,}\b", "[REDACTED API KEY]", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{16,}\b", "[REDACTED API KEY]", text)
    text = re.sub(r"(?i)([A-Z]:\\Users\\)[^\\\s]+", r"\1<user>", text)
    text = re.sub(r"(?i)(/home/)[^/\s]+", r"\1<user>", text)
    return text[:max(1, int(limit))]


def _incident_signature(error: Any) -> str:
    """Reduce an error to the signal that identifies its root cause.

    Fingerprints must not split one recurring failure into a new row every
    time a producer appends a hint after the first sentence.  The browser
    URL guard is the observed case: the same ``open`` refusal is emitted
    with different schemes, with no hint, and with long 'use act(...)'
    guidance attached to the same first sentence.
    """
    text = _norm_key(error)
    text = re.sub(r"\(scheme '[^']+' is not allowed\)", "", text)
    text = re.sub(r"\s+([.!?])", r"\1", text)
    head = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0].strip()
    # Keep a one-sentence browser refusal whole; generic messages collapse
    # to their first sentence so trailing advice cannot fork the group.
    return head or text


def _incident_fingerprint(tool: Any, error: Any) -> str:
    sig = _incident_signature(error)
    return hashlib.sha256(f"{_norm_key(tool)}\0{sig}".encode("utf-8", "replace")).hexdigest()


def _sanitize_context(value: Any, key: str = "", depth: int = 0) -> Any:
    """Bound context size and redact credential-like fields recursively."""
    if _SECRET_FIELD_RE.search(str(key or "")):
        return "[REDACTED]"
    if depth >= 4:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for raw_key, item in list(value.items())[:30]:
            safe_key = _redact_text(raw_key, 80)
            clean[safe_key] = _sanitize_context(item, safe_key, depth + 1)
        return clean
    if isinstance(value, (list, tuple)):
        return [_sanitize_context(item, key, depth + 1) for item in list(value)[:20]]
    if isinstance(value, str):
        return _redact_text(value, 500)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _redact_text(type(value).__name__, 80)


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
        """Append a structured incident, redacting credential-like content before persistence."""
        tool_s = _redact_text(tool or "unknown", 120) or "unknown"
        err_s = _redact_text(error, 1000)
        sig = (_norm_key(tool_s), _norm_key(err_s))
        safe_context = _sanitize_context(context)
        with self._lock:
            prev = max(
                (int(r.get("count") or 1) for r in _read_jsonl(self.incidents_path)
                 if (_norm_key(r.get("tool", "")), _norm_key(r.get("error", ""))) == sig),
                default=0,
            )
            entry = {
                "id": f"inc-{uuid.uuid4().hex[:10]}", "ts": _now_iso(), "tool": tool_s, "error": err_s,
                "context": safe_context, "count": prev + 1, "kind": str(kind or "tool_error"),
            }
            _append_jsonl(self.incidents_path, entry)
        return entry

    def capture_incident(
        self, tool: str, error: str, context: Any = "", *, kind: str = "auto_tool_error",
    ) -> dict[str, Any]:
        """Capture an automatically observed failure, grouping repeats without duplicating payloads."""
        tool_s = _redact_text(tool or "unknown", 120) or "unknown"
        err_s = _redact_text(error, 1000) or "Unknown error"
        safe_context = _sanitize_context(context)
        fingerprint = _incident_fingerprint(tool_s, err_s)
        now = _now_iso()
        with self._lock:
            rows = _read_jsonl(self.incidents_path)
            # Match a canonical fingerprint first, then legacy stored
            # fingerprints that normalize to the same root-cause signature.
            aliases = {
                str(row.get("fingerprint") or "")
                for row in rows
                if row.get("fingerprint")
                and row.get("kind") != "occurrence"
                and _incident_fingerprint(row.get("tool", ""), row.get("error", "")) == fingerprint
            }
            if fingerprint not in aliases:
                aliases.add(fingerprint)
            first = next((row for row in reversed(rows)
                          if str(row.get("fingerprint") or "") in aliases and row.get("kind") != "occurrence"), None)
            if first is None:
                entry = {
                    "id": f"inc-{uuid.uuid4().hex[:10]}", "ts": now, "last_seen": now,
                    "tool": tool_s, "error": err_s, "context": safe_context,
                    "count": 1, "kind": str(kind or "auto_tool_error"), "fingerprint": fingerprint,
                }
                _append_jsonl(self.incidents_path, entry)
                return dict(entry, deduplicated=False)

            stored_fp = str(first.get("fingerprint") or fingerprint)
            # Running total per stored alias: base + occurrence rows are
            # separate physical events, so count rows per alias and sum
            # aliases.  `count` on a row is a historical running total for
            # whichever alias was merged last and must NOT be summed —
            # doing so double-counts after every merge.
            per_alias: dict[str, int] = {a: 0 for a in aliases}
            for row in rows:
                row_fp = str(row.get("fingerprint") or "")
                if row_fp in per_alias:
                    per_alias[row_fp] += 1
            prior_total = sum(per_alias.values())
            if not prior_total:
                prior_total = int(first.get("count") or 1)
            count = prior_total + 1
            _append_jsonl(self.incidents_path, {
                "id": first.get("id"), "ts": now, "fingerprint": stored_fp,
                "kind": "occurrence", "count": count,
            })
            return {
                **first, "count": count, "last_seen": now, "deduplicated": True,
            }

    def list_incidents(self, limit: int = 50, tool: Optional[str] = None) -> list[dict[str, Any]]:
        """Return legacy incidents plus automatically captured incidents grouped by fingerprint."""
        with self._lock:
            rows = _read_jsonl(self.incidents_path)
        legacy: list[dict[str, Any]] = []
        grouped: dict[str, dict[str, Any]] = {}
        # Physical events per canonical signature: every base/occurrence row
        # is one event.  Row-level `count` values are historical running
        # totals and must never be summed (that double-counts merges).
        event_counts: dict[str, int] = {}
        last_seen_by_key: dict[str, str] = {}
        for row in rows:
            fingerprint = str(row.get("fingerprint") or "")
            if not fingerprint:
                legacy.append(row)
                continue
            key = _incident_fingerprint(row.get("tool", ""), row.get("error", "")) if row.get("kind") != "occurrence" else ""
            if row.get("kind") == "occurrence":
                # Occurrence rows carry no tool/error of their own; resolve
                # them through the base row that shares their fingerprint.
                base = next((r for r in rows if str(r.get("fingerprint") or "") == fingerprint and r.get("kind") != "occurrence"), None)
                if base is None:
                    continue
                key = _incident_fingerprint(base.get("tool", ""), base.get("error", ""))
            event_counts[key] = event_counts.get(key, 0) + 1
            stamp = str(row.get("ts") or row.get("last_seen") or "")
            if stamp > last_seen_by_key.get(key, ""):
                last_seen_by_key[key] = stamp
            if row.get("kind") == "occurrence":
                continue
            current = grouped.get(key)
            if current is None:
                grouped[key] = dict(row)
            else:
                prev_stamp = str(current.get("last_seen") or current.get("ts") or "")
                if stamp > prev_stamp:
                    current["last_seen"] = stamp
        merged: dict[str, dict[str, Any]] = {}
        for key, row in grouped.items():
            merged[key] = {**row, "count": event_counts.get(key, int(row.get("count") or 1)),
                           "last_seen": last_seen_by_key.get(key) or row.get("last_seen") or row.get("ts") or ""}
        combined = legacy + list(merged.values())
        if tool:
            want = _norm_key(tool)
            combined = [row for row in combined if _norm_key(row.get("tool", "")) == want]
        combined.sort(key=lambda row: str(row.get("last_seen") or row.get("ts") or ""))
        return list(reversed(combined[-max(1, int(limit)):]))


    @staticmethod
    def _lesson_entry_id(fingerprint: str) -> str:
        return f"evo-lesson-{hashlib.sha256(str(fingerprint).encode('utf-8')).hexdigest()[:12]}"

    def promote_incident_to_lesson(
        self, tool_or_fingerprint: str, error: str = ""
    ) -> dict[str, Any]:
        """Promote a repeated incident group into an append-only ledger lesson.

        Accepts either ``(tool, error)`` or a bare incident fingerprint. The
        group must have reached ``repeat_threshold`` physical events.
        Re-promoting refreshes the lesson count with one new ledger row under
        the same deterministic entry_id instead of duplicating lessons.
        """
        fp_arg = str(tool_or_fingerprint or "").strip()
        if error:
            cand_fp = _incident_fingerprint(
                tool_or_fingerprint, _redact_text(error, 1000)
            )
        else:
            cand_fp = fp_arg
        incidents = self.list_incidents(limit=10000)
        pool = [
            r for r in incidents
            if r.get("fingerprint") and str(r.get("fingerprint")) == cand_fp
        ]
        if not pool:
            pool = [
                r for r in incidents
                if r.get("fingerprint")
                and _incident_fingerprint(r.get("tool", ""), r.get("error", "")) == cand_fp
            ]
        if not pool:
            return {"ok": False, "count": 0, "reason": "incident_not_found"}
        incident = max(
            pool,
            key=lambda r: (
                int(r.get("count") or 1),
                str(r.get("last_seen") or r.get("ts") or ""),
            ),
        )
        count = int(incident.get("count") or 1)
        if count < self.repeat_threshold:
            return {"ok": False, "count": count, "reason": "threshold_not_met"}
        canonical_fp = _incident_fingerprint(
            incident.get("tool", ""), incident.get("error", "")
        ) or str(incident.get("fingerprint") or "")
        tool_s = _redact_text(incident.get("tool") or "unknown", 120) or "unknown"
        err_s = _redact_text(incident.get("error") or "Unknown error", 1000)
        entry_id = self._lesson_entry_id(canonical_fp)
        rec = {
            "entry_id": entry_id, "id": entry_id, "ts": _now_iso(),
            "kind": "incident_lesson", "status": "applied",
            "tool": tool_s, "error": err_s,
            "summary": f"{tool_s} failed repeatedly: {err_s[:180]}",
            "detail": f"Repeated {count}x (>= {self.repeat_threshold} threshold).",
            "fingerprint": canonical_fp,
            "incident_id": str(incident.get("id") or ""),
            "count": count, "repeat_threshold": self.repeat_threshold,
            "last_seen": str(incident.get("last_seen") or incident.get("ts") or ""),
            "promoted_from": "incident",
        }
        with self._lock:
            _append_jsonl(self.ledger_path, rec)
        return {
            "ok": True, "entry_id": entry_id, "count": count,
            "fingerprint": canonical_fp, "tool": tool_s, "error": err_s,
            "summary": rec["summary"],
        }

    def list_lessons(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return merged incident lessons (latest ledger row per entry_id)."""
        with self._lock:
            rows = _read_jsonl(self.ledger_path)
        merged_by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for row in rows:
            if row.get("kind") != "incident_lesson":
                continue
            eid = str(row.get("entry_id") or row.get("id") or "")
            if not eid:
                continue
            if eid not in merged_by_id:
                merged_by_id[eid] = dict(row)
                order.append(eid)
            else:
                merged_by_id[eid].update(row)
        lessons = [merged_by_id[eid] for eid in order]
        lessons.sort(key=lambda r: str(r.get("ts") or ""))
        return list(reversed(lessons[-max(1, int(limit)):]))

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

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _split_test_cmd(test_cmd: str | Sequence[str]) -> list[str]:
        if not isinstance(test_cmd, str):
            return [str(x) for x in test_cmd]
        parts = shlex.split(test_cmd, posix=(os.name != "nt"))
        if os.name == "nt":
            parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ("'", '"') else p for p in parts]
        return parts

    _DISALLOWED_PYTEST_FLAGS = frozenset({
        "--version", "-V", "--help", "-h", "--collect-only", "--co", "--fixtures", "--markers",
    })

    def _run_test_cmd(self, test_cmd: str | Sequence[str], cwd: Path, timeout: int) -> tuple[bool, str]:
        """Run pytest only, without a shell, inside the isolated verification workspace."""
        try:
            argv = self._split_test_cmd(test_cmd)
            if not argv:
                return False, "Empty test command."
            executable = Path(argv[0]).name.casefold()
            is_pytest = executable in {"pytest", "pytest.exe"}
            is_python_pytest = (
                len(argv) >= 3
                and Path(argv[0]).resolve() == Path(os.sys.executable).resolve()
                and argv[1:3] == ["-m", "pytest"]
            )
            if not (is_pytest or is_python_pytest):
                return False, "Test command rejected: only pytest or the current Python interpreter with -m pytest is allowed."
            pytest_args = argv[3:] if is_python_pytest else argv[1:]
            if any(arg in self._DISALLOWED_PYTEST_FLAGS for arg in pytest_args):
                return False, "Test command rejected: info/collect-only pytest flags cannot verify a patch."
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run(
                argv, cwd=str(cwd), shell=False, capture_output=True, text=True,
                timeout=timeout, stdin=subprocess.DEVNULL, encoding="utf-8",
                errors="replace", env=env,
            )
            return proc.returncode == 0, ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-4000:]
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return False, str(exc)

    def propose_code_patch(
        self, incident_id: str, target_file: Path | str, old_text: str, new_text: str,
        test_cmd: str | Sequence[str] = "pytest", *, approval_queue: Any = None,
        cwd: Optional[Path | str] = None, timeout: int = 60,
        test_runner: Optional[Callable[[Path], tuple[bool, str]]] = None,
    ) -> dict[str, Any]:
        """Verify a proposed patch in a disposable project copy; never mutate the live target."""
        raw_target = Path(target_file)
        if cwd:
            project_root = Path(cwd).resolve()
            target = (project_root / raw_target).resolve() if not raw_target.is_absolute() else raw_target.resolve()
        else:
            target = raw_target.resolve()
            project_root = target.parent
        if not target.is_file():
            raise FileNotFoundError(f"Target file not found: {target}")
        try:
            relative_target = target.relative_to(project_root)
        except ValueError as exc:
            raise ValueError("target_file must be inside the verification project root") from exc
        if not old_text or old_text not in target.read_text(encoding="utf-8"):
            raise ValueError("old_text not found in target_file")

        orig_bytes = target.read_bytes()
        orig_text = orig_bytes.decode("utf-8")
        baseline_sha = hashlib.sha256(orig_bytes).hexdigest()
        patched_text = orig_text.replace(old_text, new_text, 1)
        patched_bytes = patched_text.encode("utf-8")
        patch_sha = hashlib.sha256(patched_bytes).hexdigest()
        diff_str = "".join(difflib.unified_diff(
            orig_text.splitlines(keepends=True), patched_text.splitlines(keepends=True),
            fromfile=f"a/{relative_target.as_posix()}", tofile=f"b/{relative_target.as_posix()}",
        ))
        entry_id = f"evo-{uuid.uuid4().hex[:10]}"
        snap_dir = self.snapshots_dir / entry_id
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_path, patch_path = snap_dir / f"{target.name}.orig.bak", snap_dir / f"{target.name}.patched"
        shutil.copy2(target, snap_path)
        patch_path.write_bytes(patched_bytes)
        argv = self._split_test_cmd(test_cmd)
        with self._lock:
            _append_jsonl(self.ledger_path, {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch", "incident_id": str(incident_id or ""),
                "status": "proposed", "target_file": str(target), "project_root": str(project_root),
                "relative_target": relative_target.as_posix(), "diff": diff_str,
                "snapshot_path": str(snap_path), "patch_path": str(patch_path),
                "baseline_sha256": baseline_sha, "patch_sha256": patch_sha, "test_cmd": argv,
            })

        passed, output = False, ""
        try:
            with tempfile.TemporaryDirectory(prefix="hark-evo-verify-") as tmp:
                work_root = Path(tmp) / "project"
                shutil.copytree(
                    project_root, work_root, dirs_exist_ok=True, symlinks=True,
                    ignore=shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".hark"),
                )
                work_target = work_root / relative_target
                work_target.parent.mkdir(parents=True, exist_ok=True)
                work_target.write_bytes(patched_bytes)
                passed, output = test_runner(work_target) if test_runner else self._run_test_cmd(
                    argv, work_root, timeout
                )
        except Exception as exc:
            passed, output = False, f"Isolated verification failed: {exc}"

        if not passed:
            rec = {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch", "incident_id": str(incident_id or ""),
                "status": "rejected", "target_file": str(target), "diff": diff_str, "test_passed": False,
                "test_output": output, "snapshot_path": str(snap_path), "approval_id": None,
                "baseline_sha256": baseline_sha, "patch_sha256": patch_sha,
            }
            with self._lock:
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
            "project_root": str(project_root), "relative_target": relative_target.as_posix(),
            "baseline_sha256": baseline_sha, "patch_sha256": patch_sha,
            "tier": 4, "click_only": True, "approval_id": approval_id,
        }
        with self._lock:
            _append_jsonl(self.ledger_path, rec)
        return rec

    def apply_evolution(self, entry_id: str, *, approved_source: str = "ui_click") -> dict[str, Any]:
        """Apply a verified patch only if the live file still matches the tested baseline."""
        if approved_source != "ui_click":
            raise PermissionError("Tier 4 dev evolution patches require explicit UI click approval.")
        entry = self.get_entry(entry_id)
        if not entry:
            raise KeyError(f"Unknown evolution entry '{entry_id}'")
        if entry.get("status") != "verified":
            raise ValueError(f"Entry '{entry_id}' is '{entry.get('status')}', expected 'verified'")
        target = Path(entry["target_file"]).resolve()
        project_root = Path(entry.get("project_root") or target.parent).resolve()
        try:
            target.relative_to(project_root)
        except ValueError as exc:
            raise ValueError("Evolution target escaped its recorded project root") from exc
        patch_path, snap_path = Path(entry["patch_path"]), Path(entry["snapshot_path"])
        if not target.is_file() or not patch_path.is_file() or not snap_path.is_file():
            raise FileNotFoundError("Target, verified patch, or original snapshot is missing")
        with self._lock:
            current_sha = self._sha256(target)
            if current_sha != entry.get("baseline_sha256"):
                raise RuntimeError("Apply refused: target changed after verification; create a fresh proposal.")
            if self._sha256(patch_path) != entry.get("patch_sha256"):
                raise RuntimeError("Apply refused: verified patch content has changed.")
            tmp = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:8]}.apply")
            shutil.copy2(patch_path, tmp)
            os.replace(tmp, target)
            rec = {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch", "status": "applied",
                "target_file": str(target), "snapshot_path": str(snap_path),
                "baseline_sha256": entry.get("baseline_sha256"), "patch_sha256": entry.get("patch_sha256"),
                "approved_source": approved_source,
            }
            _append_jsonl(self.ledger_path, rec)
            return rec

    def rollback_evolution(self, entry_id: str) -> dict[str, Any]:
        """Rollback only while the live file still equals the exact patch HARK applied."""
        entry = self.get_entry(entry_id)
        if not entry:
            return {"ok": False, "error": f"Unknown evolution entry '{entry_id}'"}
        if entry.get("status") != "applied":
            return {"ok": False, "error": f"Rollback requires an applied entry; current status is '{entry.get('status')}'"}
        snap = Path(str(entry.get("snapshot_path") or ""))
        target = Path(str(entry.get("target_file") or "")).resolve()
        project_root = Path(entry.get("project_root") or target.parent).resolve()
        try:
            target.relative_to(project_root)
        except ValueError:
            return {"ok": False, "error": "Rollback refused: target escaped its recorded project root"}
        if not snap.is_file() or not target.is_file():
            return {"ok": False, "error": f"Snapshot or target missing for '{entry_id}'"}
        with self._lock:
            if self._sha256(snap) != entry.get("baseline_sha256"):
                return {"ok": False, "error": "Rollback refused: original snapshot integrity check failed."}
            if self._sha256(target) != entry.get("patch_sha256"):
                return {"ok": False, "error": "Rollback refused: target changed after HARK applied the patch; manual reconciliation required."}
            tmp = target.with_suffix(f"{target.suffix}.{uuid.uuid4().hex[:8]}.undo")
            shutil.copy2(snap, tmp)
            os.replace(tmp, target)
            _append_jsonl(self.ledger_path, {
                "entry_id": entry_id, "ts": _now_iso(), "kind": "code_patch",
                "status": "rolled_back", "target_file": str(target), "snapshot_path": str(snap),
                "baseline_sha256": entry.get("baseline_sha256"), "patch_sha256": entry.get("patch_sha256"),
            })
        return {"ok": True, "entry_id": entry_id, "restored": str(target), "status": "rolled_back"}
