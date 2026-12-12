"""Unlocked Multi-Root File Toolkit for hark v3.

Configurable ``fs_access_mode``: ``"project"`` | ``"workspace"`` | ``"user_home"``
(default ``"user_home"`` for READ, ``"workspace"``/``project_root`` for WRITE).
Hard Secret Blocklist is ALWAYS enforced.
"""

from __future__ import annotations

import datetime as _dt
import difflib
import fnmatch
import hashlib
import os
from pathlib import Path
import re
from typing import Any, Optional
import xml.etree.ElementTree as ET
import zipfile

from hark.core.policy import is_secret_path as _policy_is_secret_path

_FILE_MAX_BYTES, _FILE_MAX_LINES = 512_000, 400
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache", ".pytest_cache"})


def is_secret_path(path: Path | str) -> bool:
    """Hard secret blocklist enforced unconditionally across all modes."""
    return _policy_is_secret_path(path)


def _within(target: Path, root: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False

def _ctx_roots(ctx: Optional[dict[str, Any]]) -> tuple[Optional[Path], Optional[Path], Path]:
    c = ctx or {}
    proj = Path(c["project_root"]).expanduser().resolve() if c.get("project_root") else None
    ws_raw = c.get("workspace_root") or c.get("project_root")
    ws = Path(ws_raw).expanduser().resolve() if ws_raw else proj
    home = Path(c.get("user_home") or Path.home()).expanduser().resolve()
    return proj, ws, home

def _allowed_roots(ctx: Optional[dict[str, Any]], *, for_write: bool = False) -> list[Path]:
    c = ctx or {}
    proj, ws, home = _ctx_roots(c)
    mode = str(c.get("fs_write_mode" if for_write and "fs_write_mode" in c else "fs_access_mode")
               or ("workspace" if for_write else "user_home")).strip().lower()
    cand = (proj,) if mode == "project" else ((ws, proj) if mode == "workspace" else (home, ws, proj))
    return list(dict.fromkeys(r for r in cand if r is not None)) or [Path.cwd().resolve()]

def write_is_mutating(raw_path: str, ctx: Optional[dict[str, Any]] = None) -> bool:
    """Writes are mutating; the scope check in resolve_scoped_path still gates the path."""
    return True


def resolve_scoped_path(raw_path: str, ctx: Optional[dict[str, Any]] = None, *, for_write: bool = False) -> Path:
    """Resolve relative or absolute path inside allowed scope; always block secrets."""
    raw = str(raw_path or "").strip()
    proj, ws, _ = _ctx_roots(ctx)
    base = proj or ws or Path.cwd().resolve()
    target = base if not raw else ((Path(raw).expanduser()) if Path(raw).expanduser().is_absolute() else base / Path(raw).expanduser()).resolve()
    if is_secret_path(raw) or is_secret_path(target):
        raise PermissionError(f"Access denied by secret blocklist: {raw_path}")
    roots = _allowed_roots(ctx, for_write=for_write)
    if not any(_within(target, r) for r in roots):
        raise PermissionError(f"Path is outside allowed scope ({roots[0]}): {raw_path}")
    return target

def _clamp(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(int(val), hi))
    except (TypeError, ValueError):
        return default


def _near_misses(target: Path, ctx: Optional[dict[str, Any]], limit: int = 5) -> list[str]:
    wanted = target.name.lower()
    for parent in (target, *target.parents):
        if not parent.is_dir():
            continue
        try:
            kids = [p for p in parent.iterdir() if p.is_file() and not is_secret_path(p)]
        except OSError:
            return []
        scored = sorted(
            ((difflib.SequenceMatcher(None, wanted, p.name.lower()).ratio(), str(p)) for p in kids),
            reverse=True,
        )
        return [p for score, p in scored[:limit] if score >= 0.5]
    return []


def fs_list(path: str = "", depth: int = 2, include_hidden: bool = False,
            ctx: Optional[dict[str, Any]] = None, offset: int = 0) -> dict[str, Any]:
    """List directory tree up to ``depth`` levels cleanly, omitting secret paths."""
    try:
        root = resolve_scoped_path(path, ctx, for_write=False)
    except PermissionError as exc:
        return {"error": str(exc)}
    if not root.exists():
        near = _near_misses(root, ctx)
        err = {"error": f"Path not found: {path or root} (resolved to {root})"}
        if near:
            err["suggestions"] = near
            err["error"] += ". Did you mean: " + ", ".join(near[:3]) + "?"
        return err
    if root.is_file():
        return {"root": str(root), "count": 1, "entries": [{"path": root.name, "type": "file", "size": root.stat().st_size}]}

    max_depth, entries, cap = _clamp(depth, 2, 1, 6), [], 300
    start = max(0, int(offset or 0))
    want = cap + start                                                                    

    def _walk(cur: Path, level: int) -> None:
        if level > max_depth or len(entries) >= want:
            return
        try:
            kids = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for ch in kids:
            if len(entries) >= want or ch.is_symlink() or (not include_hidden and ch.name.startswith(".")) or is_secret_path(ch):
                continue
            if ch.is_dir() and ch.name in _SKIP_DIRS:
                continue
            rel = ch.relative_to(root).as_posix()
            if ch.is_dir():
                entries.append({"path": rel + "/", "type": "dir", "depth": level})
                _walk(ch, level + 1)
            else:
                entries.append({"path": rel, "type": "file", "size": ch.stat().st_size, "depth": level})

    _walk(root, 1)
    page = entries[start:start + cap]
    more = len(entries) > start + len(page)
    out: dict[str, Any] = {"root": str(root), "count": len(page), "truncated": more, "entries": page}
    if start:
        out["offset"] = start
    if more:
        out["next_offset"] = start + len(page)
    return out


_TOKEN_SPLIT_RE = re.compile(r"[\s_\-./\\]+")
_BACKUP_RE = re.compile(r"\.(?:bak|redo)-\d+")


def _is_backup(name: str) -> bool:
    return bool(_BACKUP_RE.search(str(name or "")))


def _norm(text: str) -> str:
    return _TOKEN_SPLIT_RE.sub(" ", str(text or "").lower()).strip()


def _content_hits(base: Path, needle: str, candidates: list[Path], limit: int) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    budget = 8_000_000
    for fp in candidates:
        if budget <= 0:
            break
        try:
            raw = fp.read_bytes()
        except OSError:
            continue
        budget -= len(raw)
        if b"\x00" in raw[:2048]:
            continue
        for lineno, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if needle in line.lower():
                hits.append({"path": str(fp), "rel": fp.relative_to(base).as_posix(), "line": lineno, "text": line[:200]})
                break
        if len(hits) >= limit:
            break
    return hits


def fs_find(pattern: str, root: str = "", limit: int = 40,
            ctx: Optional[dict[str, Any]] = None, content: bool = True) -> dict[str, Any]:
    """Ranked filename search: exact, prefix, substring, then token match over the whole relative path."""
    pat = str(pattern or "").strip()
    if not pat:
        return {"error": "A search pattern is required."}
    try:
        base = resolve_scoped_path(root, ctx, for_write=False)
    except PermissionError as exc:
        return {"error": str(exc)}
    if not base.is_dir():
        return {"error": f"Search root is not a directory: {root or base}"}
    max_hits, is_glob, pat_low = _clamp(limit, 40, 1, 200), any(c in pat for c in "*?[]"), pat.lower()
    tokens = [t for t in _norm(pat).split(" ") if t]
    scored: list[tuple[int, int, int, dict[str, Any]]] = []
    names: list[str] = []
    candidates: list[Path] = []
    scanned = 0
    capped = False
    for dp, dirs, files in os.walk(base):
        cur = Path(dp)
        dirs[:] = [d for d in sorted(dirs) if d not in _SKIP_DIRS and not (cur / d).is_symlink() and not is_secret_path(cur / d)]
        for fn in sorted(files):
            fp = cur / fn
            if fp.is_symlink() or is_secret_path(fp):
                continue
            scanned += 1
            if scanned > 20000:
                capped = True
                break
            if _is_backup(fn):
                continue
            low, rel = fn.lower(), fp.relative_to(base).as_posix()
            names.append(fn)
            if content and len(candidates) < 400:
                try:
                    if 0 < fp.stat().st_size <= _FILE_MAX_BYTES:
                        candidates.append(fp)
                except OSError:
                    pass
            if is_glob:
                if not fnmatch.fnmatch(low, pat_low):
                    continue
                score = 3
            else:
                hay_name, hay_rel = _norm(low), _norm(rel)
                if low == pat_low:
                    score = 5
                elif Path(fn).stem.lower() == pat_low:
                    score = 6                                                         
                elif low.startswith(pat_low):
                    score = 4
                elif pat_low in low:
                    score = 3
                elif tokens and all(t in hay_name for t in tokens):
                    score = 2
                elif pat_low in hay_rel or (tokens and all(t in hay_rel for t in tokens)):
                    score = 1
                else:
                    continue
            scored.append((score, rel.count("/"), len(fn), {"path": str(fp), "rel": rel, "name": fn}))
        if capped:
            break
    scored.sort(key=lambda row: (-row[0], row[1], row[2], row[3]["rel"]))
    matches = [row[3] for row in scored[:max_hits]]
    out: dict[str, Any] = {
        "root": str(base), "pattern": pat, "count": len(matches), "total": len(scored),
        "truncated": len(scored) > max_hits, "matches": matches,
    }
    if capped:
        out["scan_capped"] = True
    if not matches:
        out["suggestions"] = difflib.get_close_matches(pat, names, n=5, cutoff=0.5)
        if content:
            out["content_hits"] = _content_hits(base, pat_low, candidates, max_hits)
            out["note"] = "No filename matched; content_hits lists files whose text contains the pattern."
    return out


def _extract_docx_lines(path: Path) -> list[str]:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return []
        root = ET.fromstring(zf.read("word/document.xml"))
    return [t for p in root.iter(f"{ns}p") if (t := "".join(n.text or "" for n in p.iter(f"{ns}t")).strip())]


def _extract_pdf_lines(path: Path) -> tuple[Optional[list[str]], Optional[str]]:
    try:
        import pypdf                                  
        return "\n".join((p.extract_text() or "") for p in pypdf.PdfReader(str(path)).pages).splitlines(), None
    except ImportError:
        try:
            import fitz                                  
            with fitz.open(str(path)) as doc:
                return "\n".join(p.get_text() for p in doc).splitlines(), None
        except ImportError:
            return None, "PDF reading requires pypdf or pymupdf (install with: pip install pypdf)."
        except Exception as exc:
            return None, f"Could not read PDF: {exc}"


def fs_read(path: str, offset: int = 1, limit: int = 400,
            ctx: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Read text/code/.docx/.pdf files from relative or absolute allowed paths."""
    try:
        target = resolve_scoped_path(path, ctx, for_write=False)
    except PermissionError as exc:
        return {"error": str(exc)}
    if not target.is_file():
        if target.is_dir():
            return {"error": f"Path is a directory, not a file: {path}. Use files action='list' to inspect it."}
        near = _near_misses(target, ctx)
        err = {"error": f"File not found: {path} (resolved to {target})"}
        if near:
            err["suggestions"] = near
            err["error"] += ". Did you mean: " + ", ".join(near[:3]) + "?"
        return err
    lim, suf = _clamp(limit, _FILE_MAX_LINES, 1, _FILE_MAX_LINES), target.suffix.lower()
    if suf == ".docx":
        try:
            lines = _extract_docx_lines(target)
        except (OSError, zipfile.BadZipFile, ET.ParseError) as exc:
            return {"error": f"Could not read .docx file: {exc}"}
    elif suf == ".pdf":
        lines, err = _extract_pdf_lines(target)
        if err or lines is None:
            return {"error": err or "Could not extract PDF text."}
    else:
        try:
            size = target.stat().st_size
            with target.open("rb") as fh:
                if b"\x00" in fh.read(4096):
                    return {"error": "Binary file cannot be read as text."}
        except OSError as exc:
            return {"error": f"Could not read file: {exc}"}
        if size > _FILE_MAX_BYTES:
            start, win, total = _clamp(offset, 1, 1, 10_000_000), [], 0
            with target.open("r", encoding="utf-8", errors="replace") as fh:
                for idx, raw_line in enumerate(fh, 1):
                    total = idx
                    if start <= idx <= start + lim - 1:
                        win.append(f"{idx:>5}  {raw_line.rstrip(chr(10)).rstrip(chr(13))}")
            return {"path": str(target), "lines": total, "from": start,
                    "to": start + len(win) - 1 if win else start, "text": "\n".join(win)}
        lines = target.read_bytes().decode("utf-8", errors="replace").splitlines()
    start = _clamp(offset, 1, 1, max(1, len(lines)))
    win = lines[start - 1:start - 1 + lim]
    return {"path": str(target), "lines": len(lines), "from": start,
            "to": start + len(win) - 1 if win else start,
            "text": "\n".join(f"{start + i:>5}  {ln}" for i, ln in enumerate(win))}


def fs_grep(pattern: str, root: str = "", glob: str = "*", ignore_case: bool = True,
            limit: int = 30, ctx: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Regex/literal search across files in allowed scope (Unicode/Thai safe)."""
    if not pattern:
        return {"error": "A search pattern is required."}
    try:
        base = resolve_scoped_path(root, ctx, for_write=False)
    except PermissionError as exc:
        return {"error": str(exc)}
    if not base.is_file() and not base.is_dir():
        return {"error": f"Search root is not a directory: {root or base}"}
    flags = re.IGNORECASE if ignore_case else 0
    regex_note = ""
    try:
        rx = re.compile(pattern, flags)
    except re.error as exc:
        # Invalid regex: search literally AND tell the caller it happened,
        # so a typo'd pattern cannot masquerade as "no matches".
        rx = re.compile(re.escape(pattern), flags)
        regex_note = f"invalid regex ({exc}); searched literally"
    max_hits, hits = _clamp(limit, 30, 1, 200), []
    files = [base] if base.is_file() else []
    if base.is_dir():
        for dp, dirs, fns in os.walk(base):
            cur = Path(dp)
            dirs[:] = [d for d in sorted(dirs) if d not in _SKIP_DIRS and not is_secret_path(cur / d)]
            files.extend(cur / fn for fn in sorted(fns) if not (cur / fn).is_symlink()
                         and not is_secret_path(cur / fn) and not _is_backup(fn) and fnmatch.fnmatch(fn, glob))
    for fp in files:
        try:
            if fp.stat().st_size > _FILE_MAX_BYTES or b"\x00" in (raw := fp.read_bytes())[:2048]:
                continue
        except OSError:
            continue
        for lineno, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if rx.search(line):
                rel = fp.relative_to(base).as_posix() if base.is_dir() else fp.name
                hits.append({"path": str(fp), "rel": rel, "line": lineno, "text": line[:240]})
                if len(hits) >= max_hits:
                    out = {"root": str(base), "pattern": pattern, "count": len(hits), "truncated": True, "hits": hits}
                    if regex_note:
                        out["note"] = regex_note
                    return out
    out = {"root": str(base), "pattern": pattern, "count": len(hits), "truncated": False, "hits": hits}
    if regex_note:
        out["note"] = regex_note
    return out


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _apply_hunks(original: str, mode: str, old: str, new: str,
                 edits: Optional[list[dict[str, Any]]]) -> tuple[Optional[str], Optional[str]]:
    if mode == "create":
        return new, None
    if mode == "append":
        return original + ("" if not original or original.endswith("\n") else "\n") + new, None
    updated = original
    for idx, h in enumerate(edits if isinstance(edits, list) and edits else [{"old": old, "new": new}], 1):
        tgt, rep = str(h.get("old") or ""), str(h.get("new") or "")
        if not tgt:
            return None, f"Edit hunk #{idx} requires non-empty 'old' text."
        cnt = updated.count(tgt)
        if cnt == 0:
            return None, f"Edit hunk #{idx} target not found."
        if cnt > 1 and not h.get("replace_all"):
            return None, f"Edit hunk #{idx} matched {cnt} times; provide more context or replace_all=True."
        updated = updated.replace(tgt, rep) if h.get("replace_all") else updated.replace(tgt, rep, 1)
    return updated, None


def fs_write(path: str, mode: str = "edit", old: str = "", new: str = "",
             edits: Optional[list[dict[str, Any]]] = None, ctx: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Create, append, or multi-hunk edit with TOCTOU digest guard and .bak-<stamp> backups."""
    op, c = str(mode or "edit").strip().lower(), (ctx or {})
    if op not in ("edit", "create", "append"):
        return {"error": f"Unsupported mode '{mode}'. Use edit, create, or append."}
    try:
        target = resolve_scoped_path(path, c, for_write=True)
    except PermissionError as exc:
        return {"error": str(exc)}
    existed = target.is_file()
    if op == "edit" and not existed:
        return {"error": f"Cannot edit missing file: {path}"}
    if op == "create" and existed:
        return {"error": f"File already exists: {path}. Use mode='edit' or 'append' to change it, or 'move' it aside first."}
    original = target.read_text(encoding="utf-8", errors="replace") if existed else ""
    digest = _sha256(original)
    updated, err = _apply_hunks(original, op, old, new, edits)
    if err or updated is None:
        return {"error": err or "Could not compute edit."}
    diff_text = "".join(difflib.unified_diff(
        original.splitlines(keepends=True), updated.splitlines(keepends=True),
        fromfile=f"a/{target.name}", tofile=f"b/{target.name}"))[:4000]
    if not c.get("approved"):
        return {"status": "needs_approval", "mutating": True,
                "path": str(target), "mode": op, "digest": digest, "diff": diff_text}
    if c.get("expected_digest") is not None and c["expected_digest"] != digest:
        return {"error": "File changed since preview (TOCTOU digest mismatch). Re-read and retry."}
    backup_name: Optional[str] = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if existed:
            backup = target.with_name(f"{target.name}.bak-{_dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}")
            backup.write_text(original, encoding="utf-8")
            backup_name = backup.name
        target.write_text(updated, encoding="utf-8")
    except OSError as exc:
        return {"error": f"Could not write file: {exc}"}
    return {"status": "applied", "path": str(target), "mode": op, "backup": backup_name,
            "digest": _sha256(updated), "diff": diff_text}


def fs_mkdir(path: str, ctx: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Create a directory (parents included) under the write-approved scope."""
    c = ctx or {}
    try:
        target = resolve_scoped_path(path, c, for_write=True)
    except PermissionError as exc:
        return {"error": str(exc)}
    if target.is_file():
        return {"error": f"Cannot create directory over existing file: {path}"}
    if target.is_dir():
        return {"status": "exists", "path": str(target)}
    if not c.get("approved"):
        return {"status": "needs_approval", "mutating": True, "path": str(target), "action": "mkdir"}
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"error": f"Could not create directory: {exc}"}
    return {"status": "created", "path": str(target)}


def fs_move(src_path: str, dst_path: str, ctx: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Move/rename inside scope. Refuses overwrite; never crosses the secret blocklist."""
    c = ctx or {}
    try:
        src = resolve_scoped_path(src_path, c, for_write=True)
        dst = resolve_scoped_path(dst_path, c, for_write=True)
    except PermissionError as exc:
        return {"error": str(exc)}
    if not src.exists():
        return {"error": f"Source not found: {src_path}"}
    if dst.exists():
        return {"error": f"Destination already exists (move will not overwrite): {dst_path}"}
    if not c.get("approved"):
        return {"status": "needs_approval", "mutating": True,
                "path": str(src), "dst": str(dst), "action": "move"}
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
    except OSError as exc:
        return {"error": f"Could not move: {exc}"}
    return {"status": "moved", "path": str(src), "dst": str(dst)}


def fs_undo(path: str, ctx: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Restore the newest unused .bak-* backup for ``path``."""
    try:
        target = resolve_scoped_path(path, ctx, for_write=True)
    except PermissionError as exc:
        return {"error": str(exc)}
    backups = [b for b in sorted(target.parent.glob(f"{target.name}.bak-*"))
               if not b.name.endswith(".used") and b.is_file() and not b.is_symlink()]
    if not backups:
        return {"error": f"No backup found for {path}."}
    newest = backups[-1]
    try:
        if target.is_file():
            target.with_name(f"{target.name}.redo-{_dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}").write_text(
                target.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
        target.write_text(newest.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
        newest.rename(newest.with_name(f"{newest.name}.used"))
    except OSError as exc:
        return {"error": f"Could not restore backup: {exc}"}
    return {"status": "restored", "path": str(target), "from": newest.name}
