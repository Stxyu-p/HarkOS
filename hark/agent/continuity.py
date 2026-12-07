"""Call Continuity Engine for hark v3.

Replaces the fragile 10-minute event journal and ASCII-only memory matcher with
atomic, bounded JSONL Call Digests and full Unicode Thai + English search.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import datetime as _dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any, Callable, Optional
import unicodedata
import uuid

from hark_paths import resolve_user_paths

DEFAULT_MAX_DIGESTS = 200
_SPLIT_RE = re.compile(r"[\s,.;:!?()\[\]{}\"'/\\|<>+=*&^%$#@~`\-]+", re.UNICODE)


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _default_store_path() -> Path:
    return resolve_user_paths().continuity_file


def normalize_unicode(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).casefold().strip()


def tokenize_unicode(text: str) -> list[str]:
    """Split on whitespace/punctuation while keeping Thai combining marks intact."""
    norm = normalize_unicode(text)
    if not norm:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for part in _SPLIT_RE.split(norm):
        part = part.strip()
        if len(part) >= 2 and part not in seen:
            seen.add(part)
            tokens.append(part)
    if not tokens and norm:
        tokens.append(norm)
    return tokens


def score_unicode_match(haystack: str, query: str) -> int:
    """Score Unicode Thai + English substring and token matches (0 = no match)."""
    q_norm = normalize_unicode(query)
    if not q_norm:
        return 0
    h_norm = normalize_unicode(haystack)
    if not h_norm:
        return 0
    score = 0
    if q_norm in h_norm:
        score += 3
    tokens = tokenize_unicode(q_norm)
    matched_tokens = sum(1 for tok in tokens if tok in h_norm)
    if matched_tokens:
        score += matched_tokens
    return score


@dataclass
class CallDigest:
    id: str = field(default_factory=lambda: f"call-{uuid.uuid4().hex[:12]}")
    started_at: str = field(default_factory=_now_iso)
    ended_at: str = field(default_factory=_now_iso)
    summary: str = ""
    open_tasks: list[str] = field(default_factory=list)
    files_touched: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    mode: str = "standalone"
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CallDigest":
        return cls(
            id=str(data.get("id") or f"call-{uuid.uuid4().hex[:12]}"),
            started_at=str(data.get("started_at") or ""),
            ended_at=str(data.get("ended_at") or ""),
            summary=str(data.get("summary") or ""),
            open_tasks=[str(x) for x in (data.get("open_tasks") or []) if str(x).strip()],
            files_touched=[str(x) for x in (data.get("files_touched") or []) if str(x).strip()],
            tools_used=[str(x) for x in (data.get("tools_used") or []) if str(x).strip()],
            mode=str(data.get("mode") or "standalone"),
            tags=[str(x) for x in (data.get("tags") or []) if str(x).strip()],
        )


class CallContinuityStore:
    """Persistent, never-expiring Call Digest store with Unicode search."""

    def __init__(
        self,
        store_path: Optional[Path] = None,
        max_digests: int = DEFAULT_MAX_DIGESTS,
    ) -> None:
        self.store_path = Path(store_path) if store_path else _default_store_path()
        self.max_digests = max(1, int(max_digests))
        self._lock = threading.Lock()

    def _read_all_unlocked(self) -> list[dict[str, Any]]:
        if not self.store_path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        try:
            text = self.store_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
        return rows

    def _atomic_write_unlocked(self, rows: list[dict[str, Any]]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
        payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        tmp.write_text(payload, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.store_path)

    def record_digest(
        self,
        summary: str,
        *,
        open_tasks: Optional[list[str]] = None,
        files_touched: Optional[list[str]] = None,
        tools_used: Optional[list[str]] = None,
        started_at: str = "",
        ended_at: str = "",
        digest_id: str = "",
        mode: str = "standalone",
        tags: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Atomically persist a structured Call Digest and keep history bounded."""
        now = _now_iso()
        digest = CallDigest(
            id=digest_id or f"call-{uuid.uuid4().hex[:12]}",
            started_at=started_at or now,
            ended_at=ended_at or now,
            summary=str(summary or "").strip(),
            open_tasks=list(open_tasks or []),
            files_touched=list(files_touched or []),
            tools_used=list(tools_used or []),
            mode=str(mode or "standalone"),
            tags=list(tags or []),
        )
        row = digest.to_dict()
        with self._lock:
            rows = self._read_all_unlocked()
            rows.append(row)
            if len(rows) > self.max_digests:
                rows = rows[-self.max_digests :]
            self._atomic_write_unlocked(rows)
        return row

    def recent_digests(self, limit: int = 3) -> list[dict[str, Any]]:
        """Return newest digests with NO 10-minute expiration window."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        with self._lock:
            rows = self._read_all_unlocked()
        return list(reversed(rows[-lim:]))

    def search_digests(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Full Unicode Thai + English substring and token search over digests."""
        q = str(query or "").strip()
        if not q:
            return self.recent_digests(limit=limit)
        with self._lock:
            rows = self._read_all_unlocked()
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for idx, row in enumerate(rows):
            blob = " ".join(
                [
                    str(row.get("summary") or ""),
                    " ".join(str(x) for x in (row.get("open_tasks") or [])),
                    " ".join(str(x) for x in (row.get("files_touched") or [])),
                    " ".join(str(x) for x in (row.get("tools_used") or [])),
                    " ".join(str(x) for x in (row.get("tags") or [])),
                ]
            )
            pts = score_unicode_match(blob, q)
            if pts > 0:
                scored.append((pts, idx, row))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[: max(1, int(limit))]]

    def build_call_context(self, limit: int = 3, mode: str = "standalone") -> str:
        """Render recent Call Digests into a compact prompt block for Standalone or Hermes."""
        digests = self.recent_digests(limit=limit)
        if not digests:
            return ""
        lines = [f"[Recent Call Continuity ({mode}, latest {len(digests)})]"]
        for d in digests:
            stamp = str(d.get("ended_at") or d.get("started_at") or "")
            summary = str(d.get("summary") or "").strip()
            line = f"- ({stamp}) {summary}"
            tasks = d.get("open_tasks") or []
            if tasks:
                line += f" | open_tasks: {', '.join(str(t) for t in tasks[:4])}"
            files = d.get("files_touched") or []
            if files:
                line += f" | files: {', '.join(str(f) for f in files[:4])}"
            tools = d.get("tools_used") or []
            if tools:
                line += f" | tools: {', '.join(str(t) for t in tools[:4])}"
            lines.append(line)
        return "\n".join(lines)

    def sync_to_memcore(
        self,
        digest: dict[str, Any],
        *,
        project: str = "hark-calls",
        runner: Optional[Callable[..., Any]] = None,
    ) -> dict[str, Any]:
        """Best-effort fail-open sync of a Call Digest to MemCore CLI."""
        summary = str(digest.get("summary") or "").strip()
        if not summary:
            return {"synced": False, "reason": "empty_summary"}
        tasks = digest.get("open_tasks") or []
        files = digest.get("files_touched") or []
        body = summary
        if tasks:
            body += f" | Open tasks: {', '.join(str(t) for t in tasks[:5])}"
        if files:
            body += f" | Files: {', '.join(str(f) for f in files[:5])}"

        cmd = ["remember", body[:1800], "--project", project, "--type", "note"]
        if runner is not None:
            try:
                res = runner(cmd)
                return {"synced": True, "project": project, "result": res}
            except Exception as exc:
                return {"synced": False, "reason": str(exc)}

        exe = shutil.which("memcore")
        if not exe:
            return {"synced": False, "reason": "memcore_unavailable"}
        try:
            proc = subprocess.run(
                [exe, *cmd],
                capture_output=True,
                text=True,
                timeout=8,
                stdin=subprocess.DEVNULL,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {"synced": False, "reason": str(exc)}
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0 or out.startswith("error:"):
            return {"synced": False, "reason": out[:240] or "memcore_error"}
        return {"synced": True, "project": project, "output": out[:240]}


CallContinuityEngine = CallContinuityStore


def recent_digests(limit: int = 3, store_path: Optional[Path] = None) -> list[dict[str, Any]]:
    return CallContinuityStore(store_path=store_path).recent_digests(limit=limit)


def search_digests(query: str, limit: int = 10, store_path: Optional[Path] = None) -> list[dict[str, Any]]:
    return CallContinuityStore(store_path=store_path).search_digests(query=query, limit=limit)


def record_digest(summary: str, store_path: Optional[Path] = None, **kwargs: Any) -> dict[str, Any]:
    return CallContinuityStore(store_path=store_path).record_digest(summary, **kwargs)


def build_call_context(
    limit: int = 3,
    mode: str = "standalone",
    store_path: Optional[Path] = None,
) -> str:
    return CallContinuityStore(store_path=store_path).build_call_context(limit=limit, mode=mode)


def sync_to_memcore(
    digest: dict[str, Any],
    *,
    project: str = "hark-calls",
    runner: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    return CallContinuityStore().sync_to_memcore(digest, project=project, runner=runner)
