"""Project file boundary for hark: read, grep, guarded edit/undo, and screen capture.

All paths are strictly scoped inside ``project_root``. Hidden files, path traversal, and
symlinks escaping ``project_root`` are refused. Every write requires explicit user approval
and verifies the file digest (TOCTOU guard) before backing up and writing.
"""

from __future__ import annotations

import base64
import datetime as _dt
import fnmatch
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Optional

_CORE_REF: Any = None


def bind_core(core_module: Any) -> None:
    global _CORE_REF
    _CORE_REF = core_module


def _core() -> Any:
    if _CORE_REF is not None:
        return _CORE_REF
    return sys.modules.get("hark_core")


_FILE_MAX_BYTES = 200_000
_FILE_MAX_LINES = 400
_GREP_MAX_HITS = 50
_GREP_MAX_FILES = 2000
_NEAR_MISS_FILES = 4000
_GREP_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache"}


def project_root() -> Optional[Path]:
    raw = str(_core().load_settings().get("project_root") or "").strip()
    if not raw:
        return None
    try:
        root = Path(raw).expanduser().resolve()
    except OSError:
        return None
    return root if root.is_dir() else None


def project_file(relative: Any) -> Path:
    """Resolve a project-relative path, refusing anything that leaves the folder or hides."""
    root = project_root()
    if root is None:
        raise ValueError("No project folder is set. Add one in hark settings first.")
    raw = str(relative or "").strip().replace("\\", "/")
    if not raw:
        raise ValueError("A file path inside the project is required.")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError("Give the path relative to the project folder.")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise ValueError("That path is outside the project folder.")
    if any(part.startswith(".") for part in parts):
        raise ValueError("Hidden files and folders are off limits.")
    target = (root / "/".join(parts)).resolve()
    if target != root and root not in target.parents:
        raise ValueError("That path is outside the project folder.")
    return target


def _near_miss(raw: Any) -> str:
    """Same file name elsewhere in the project, so a wrong path fixes itself in one turn."""
    root = project_root()
    want = str(raw or "").strip().replace("\\", "/").split("/")[-1].lower()
    if root is None or not want:
        return ""
    found: list[str] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in _GREP_SKIP_DIRS)
        for fname in sorted(filenames):
            if fname.lower() != want:
                continue
            try:
                rel = (Path(dirpath) / fname).relative_to(root)
            except ValueError:
                continue
            found.append(str(rel).replace("\\", "/"))
            if len(found) >= 3:
                return ", ".join(found)
        seen += len(filenames)
        if seen > _NEAR_MISS_FILES:
            break
    return ", ".join(found)


def _missing(raw: Any) -> dict[str, Any]:
    near = _near_miss(raw)
    if near:
        return {"error": f"No file at {raw}. Closest matches: {near}. Pass one of those as path."}
    return {"error": f"No file at {raw}."}


def _int_arg(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(number, high))


def read_project_file(args: dict[str, Any]) -> dict[str, Any]:
    """One window of a text file in the project folder, with line numbers."""
    if not _core().load_settings().get("file_tools", True):
        return {"error": "Project file reads are turned off in the hark settings."}
    try:
        path = project_file(args.get("path"))
    except ValueError as exc:
        return {"error": str(exc)}
    if not path.is_file():
        return _missing(args.get("path"))
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            head = fh.read(4096)
    except OSError as exc:
        return {"error": f"Could not read it: {exc}"}
    if b"\x00" in head:
        return {"error": "That is a binary file, not text."}

    limit = _int_arg(args.get("limit"), _FILE_MAX_LINES, 1, _FILE_MAX_LINES)
    if size <= _FILE_MAX_BYTES:
        try:
            lines = path.read_bytes().decode("utf-8", errors="replace").splitlines()
        except OSError as exc:
            return {"error": f"Could not read it: {exc}"}
        offset = _int_arg(args.get("offset"), 1, 1, max(1, len(lines)))
        window = lines[offset - 1:offset - 1 + limit]
        return {"path": str(args.get("path")), "lines": len(lines), "from": offset,
                "to": offset + len(window) - 1,
                "text": "\n".join(f"{offset + i:>5}  {line}" for i, line in enumerate(window))}

    # Large file (>200 KB): stream only the requested line window instead of rejecting the file.
    offset = _int_arg(args.get("offset"), 1, 1, 10_000_000)
    end_line = offset + limit - 1
    window_lines: list[str] = []
    byte_budget = _FILE_MAX_BYTES
    total_seen = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for lineno, raw_line in enumerate(fh, 1):
                total_seen = lineno
                if lineno < offset:
                    continue
                if lineno > end_line:
                    break
                clean = raw_line.rstrip("\r\n")
                formatted = f"{lineno:>5}  {clean}"
                if len(formatted.encode("utf-8")) > byte_budget:
                    break
                byte_budget -= len(formatted.encode("utf-8")) + 1
                window_lines.append(formatted)
    except OSError as exc:
        return {"error": f"Could not read it: {exc}"}
    if not window_lines and offset > total_seen:
        return {"error": f"Line {offset} is past the end of the file ({total_seen} lines)."}
    return {"path": str(args.get("path")), "lines": total_seen, "from": offset,
            "to": offset + len(window_lines) - 1, "truncated_file": True,
            "text": "\n".join(window_lines)}


def grep_project(args: dict[str, Any]) -> dict[str, Any]:
    """Find where a word or pattern lives in the project folder, as file:line hits."""
    if not _core().load_settings().get("file_tools", True):
        return {"error": "Project file reads are turned off in the hark settings."}
    needle = str(args.get("pattern") or "").strip()
    if not needle:
        return {"error": "pattern is required"}
    root = project_root()
    if root is None:
        return {"error": "No project folder is set. Add one in hark settings first."}
    glob = str(args.get("glob") or "*").strip() or "*"
    limit = _int_arg(args.get("limit"), 20, 1, _GREP_MAX_HITS)
    flags = re.IGNORECASE if args.get("ignore_case") else 0
    try:
        pattern = re.compile(needle, flags)
    except re.error:
        pattern = re.compile(re.escape(needle), flags)
    hits: list[dict[str, Any]] = []
    scanned = 0
    match_path = "/" in glob or "\\" in glob
    glob_norm = glob.replace("\\", "/")
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d not in _GREP_SKIP_DIRS
            )
            if len(hits) >= limit or scanned >= _GREP_MAX_FILES:
                break
            base = Path(dirpath)
            for fname in sorted(filenames):
                if len(hits) >= limit or scanned >= _GREP_MAX_FILES:
                    break
                if fname.startswith("."):
                    continue
                path = base / fname
                try:
                    rel = path.relative_to(root)
                except ValueError:
                    continue
                rel_posix = str(rel).replace("\\", "/")
                if not fnmatch.fnmatch(rel_posix if match_path else fname, glob_norm):
                    continue
                try:
                    resolved = path.resolve()
                    if resolved != root and root not in resolved.parents:
                        continue
                    if not resolved.is_file():
                        continue
                    if resolved.stat().st_size > _FILE_MAX_BYTES:
                        continue
                    text = resolved.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                scanned += 1
                for number, line in enumerate(text.splitlines(), 1):
                    if pattern.search(line):
                        hits.append({"file": rel_posix, "line": number,
                                     "text": line.strip()[:200]})
                        if len(hits) >= limit:
                            break
    except OSError as exc:
        return {"error": f"Could not search the project folder: {exc}"}
    return {"pattern": needle, "files_scanned": scanned, "hits": hits,
            "truncated": len(hits) >= limit}


# ── one narrow edit, held for approval ──────────────────────────────────────────────────────────

_EDIT_TTL = 120.0
_EDIT_LOCK = threading.Lock()
_EDIT_PENDING: dict[str, dict[str, Any]] = {}


def edit_scope_key() -> str:
    try:
        return str(_core()._home())
    except Exception:
        return "default"


def edit_project_file(args: dict[str, Any]) -> dict[str, Any]:
    """Propose one small change and park it. Nothing is written until the user approves on screen."""
    if not _core().load_settings().get("file_edits", True):
        return {"error": "Project file edits are turned off in the hark settings."}
    try:
        path = project_file(args.get("path"))
    except ValueError as exc:
        return {"error": str(exc)}
    if not path.is_file():
        return _missing(args.get("path"))
    try:
        if path.stat().st_size > _FILE_MAX_BYTES:
            return {"error": "That file is too big for a spoken edit. Change it with files(action='edit') or mission."}
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"error": f"Could not read it: {exc}"}

    op = str(args.get("op") or "replace").strip().lower()
    if op == "replace":
        old = str(args.get("old") or "")
        new = str(args.get("new") or "")
        if not old:
            return {"error": "old is required: the exact text to replace."}
        if len(old) > 4000 or len(new) > 4000:
            return {"error": "That change is too big for a spoken edit. Use files(action='edit') or mission."}
        count = text.count(old)
        if count == 0:
            return {"error": "That exact text is not in the file. read_file first, then copy it exactly."}
        if count > 1:
            return {"error": f"That text appears {count} times. Include more of the line so it is unique."}
        line = text[:text.index(old)].count("\n") + 1
        updated = text.replace(old, new, 1)
        before, after = old, new
    elif op == "append":
        new = str(args.get("new") or "")
        if not new:
            return {"error": "new is required: the line to add."}
        if len(new) > 4000:
            return {"error": "That change is too big for a spoken edit. Use files(action='edit') or mission."}
        updated = text + ("" if not text or text.endswith("\n") else "\n") + new + "\n"
        line = updated.count("\n")
        before, after = "", new
    else:
        return {"error": "op must be replace or append."}

    token = os.urandom(4).hex()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    scope = edit_scope_key()
    with _EDIT_LOCK:
        _EDIT_PENDING[scope] = {
            "id": token, "path": path, "rel": str(args.get("path")), "op": op,
            "before": before, "after": after, "line": line, "text": updated,
            "digest": digest, "tier": 2, "click_only": False, "at": time.time(),
        }
    change = {
        "id": token, "path": str(args.get("path")), "op": op, "line": line,
        "before": before[:400], "after": after[:400], "tier": 2, "click_only": False,
    }
    return {"status": "needs_approval", **change, "edit_approval": change,
            "note": "Nothing was written. Say what will change in one sentence and ask the user to "
                    "approve it on screen; only the tool result says it was applied."}


def edit_requires_click(edit_id: str = "") -> bool:
    """Whether the current parked edit is explicitly classified as click-only Tier 4."""
    scope = edit_scope_key()
    with _EDIT_LOCK:
        pending = _EDIT_PENDING.get(scope)
        if not pending or (edit_id and edit_id != pending["id"]):
            return False
        return bool(pending.get("click_only") or int(pending.get("tier") or 0) >= 4)


def issue_edit_proof(edit_id: str, *, session_id: str, approve: bool = True, ttl: float = 60.0) -> dict[str, Any]:
    """Mint a server-verifiable single-use UI click proof for the currently parked file edit."""
    from hark.core.approvals import EDIT_PROOFS

    scope = edit_scope_key()
    with _EDIT_LOCK:
        pending = _EDIT_PENDING.get(scope)
        if not pending or (edit_id and edit_id != pending["id"]):
            raise KeyError("No matching pending file edit.")
        if time.time() - float(pending["at"]) > _EDIT_TTL:
            _EDIT_PENDING.pop(scope, None)
            raise ValueError("Pending file edit has expired.")
        payload = {
            "path": pending["rel"],
            "op": pending["op"],
            "digest": pending["digest"],
            "tier": int(pending.get("tier") or 0),
            "click_only": bool(pending.get("click_only")),
            "__approval_decision__": bool(approve),
        }
        tid = str(pending["id"])
    return EDIT_PROOFS.issue(tid, "edit_project_file", payload, session_id=session_id, ttl=ttl)


def verify_edit_proof(edit_id: str, proof: Optional[str], *, session_id: Optional[str], approve: bool = True) -> Any:
    """Verify and consume a single-use UI click proof for the currently parked file edit."""
    from hark.core.approvals import EDIT_PROOFS

    scope = edit_scope_key()
    with _EDIT_LOCK:
        pending = _EDIT_PENDING.get(scope)
        if not pending or (edit_id and edit_id != pending["id"]):
            raise PermissionError("No matching pending file edit for approval proof.")
        payload = {
            "path": pending["rel"],
            "op": pending["op"],
            "digest": pending["digest"],
            "tier": int(pending.get("tier") or 0),
            "click_only": bool(pending.get("click_only")),
            "__approval_decision__": bool(approve),
        }
        tid = str(pending["id"])
    return EDIT_PROOFS.verify_and_consume(tid, "edit_project_file", payload, proof, session_id=session_id)


def answer_edit(approve: bool, edit_id: str = "") -> dict[str, Any]:
    """The user's answer to the one parked edit: apply it with a backup, or drop it."""
    scope = edit_scope_key()
    with _EDIT_LOCK:
        pending = _EDIT_PENDING.get(scope)
        if not pending:
            return {"status": "nothing pending"}
        if edit_id and edit_id != pending["id"]:
            return {"status": "nothing pending"}
        pending = dict(_EDIT_PENDING.pop(scope))
    if time.time() - float(pending["at"]) > _EDIT_TTL:
        return {"status": "expired"}
    if not approve:
        return {"status": "denied", "path": pending["rel"]}
    path: Path = pending["path"]
    try:
        current = path.read_text(encoding="utf-8")
        if hashlib.sha256(current.encode("utf-8")).hexdigest() != pending.get("digest"):
            return {"error": "The file changed since this edit was proposed. Read it again and re-propose."}
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        backup.write_text(current, encoding="utf-8")
        path.write_text(pending["text"], encoding="utf-8")
    except OSError as exc:
        return {"error": f"Could not write it: {exc}"}
    return {"status": "applied", "path": pending["rel"], "line": pending["line"],
            "backup": backup.name}


def undo_project_file(args: dict[str, Any]) -> dict[str, Any]:
    """Put back the newest backup of one file, keeping what it replaces."""
    if not _core().load_settings().get("file_edits", True):
        return {"error": "Project file edits are turned off in the hark settings."}
    try:
        path = project_file(args.get("path"))
    except ValueError as exc:
        return {"error": str(exc)}
    if not path.is_file():
        return _missing(args.get("path"))
    backups = [b for b in sorted(path.parent.glob(f"{path.name}.bak-*")) if not b.name.endswith(".used")]
    if not backups:
        return {"error": "There is no backup to undo for that file."}
    newest = backups[-1]
    try:
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        (path.parent / f"{path.name}.redo-{stamp}").write_text(path.read_text(encoding="utf-8"),
                                                              encoding="utf-8")
        path.write_text(newest.read_text(encoding="utf-8"), encoding="utf-8")
        newest.rename(newest.with_name(f"{newest.name}.used"))
    except OSError as exc:
        return {"error": f"Could not undo it: {exc}"}
    return {"status": "restored", "path": str(args.get("path")), "from": newest.name}


def capture_windows(out: Path, max_width: int) -> None:
    """Capture primary screen to JPEG using PIL.ImageGrab or ffmpeg gdigrab (avoids PowerShell AMSI blocks)."""
    try:
        from PIL import ImageGrab  # type: ignore[import-not-found]
        img = ImageGrab.grab()
        if img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((int(max_width), max(1, int(img.height * ratio))))
        img.convert("RGB").save(str(out), format="JPEG", quality=75)
        return
    except ImportError:
        pass

    ff = shutil.which("ffmpeg")
    if ff:
        subprocess.run(
            [
                ff, "-hide_banner", "-loglevel", "error",
                "-f", "gdigrab", "-i", "desktop",
                "-frames:v", "1",
                "-vf", f"scale='min({int(max_width)},iw)':-2",
                "-q:v", "5", "-y", str(out),
            ],
            check=True, timeout=10, stdin=subprocess.DEVNULL, capture_output=True,
        )
        return

    raise RuntimeError("No Windows screenshot backend found (install ffmpeg or Pillow: pip install pillow).")


def capture_screen(max_width: int = 1280, mode: Optional[str] = None) -> dict[str, Any]:
    """One screenshot of the main display (or smart-cropped window/cursor/desktop), as base64."""
    core = _core()
    if not core.load_settings().get("screen_look", False):
        return {"error": "Looking at the screen is off. The user can turn it on in hark settings."}
    if mode is not None:
        crop_mode = str(mode or "window").strip().lower()
        if crop_mode not in ("window", "cursor", "desktop"):
            return {"error": "mode must be window, cursor, or desktop."}
        try:
            root = str(Path(__file__).resolve().parent)
            if root not in sys.path:
                sys.path.insert(0, root)
            from hark.tools.vision import capture_smart
            res = capture_smart(mode=crop_mode, max_width=max_width)
            res.setdefault("max_width", max_width)
            return res
        except Exception as exc:
            return {"error": f"Could not capture the screen: {exc}"}
    tmp = Path(tempfile.mkdtemp(prefix="hark-look-"))
    out = tmp / "screen.jpg"
    mime = "image/jpeg"
    try:
        if os.name == "nt":
            core._capture_windows(out, max_width)
        elif sys.platform == "darwin":
            subprocess.run(["screencapture", "-x", "-t", "jpg", str(out)], check=True, timeout=10,
                           stdin=subprocess.DEVNULL, capture_output=True)
        else:
            shot = shutil.which("grim") or shutil.which("import")
            if not shot:
                return {"error": "No screenshot tool on this machine (install grim or imagemagick)."}
            if Path(shot).name == "import":
                args = [shot, "-window", "root", str(out)]
            else:
                out = tmp / "screen.png"
                mime = "image/png"
                args = [shot, str(out)]
            subprocess.run(args, check=True, timeout=10, stdin=subprocess.DEVNULL, capture_output=True)
        if not out.exists():
            return {"error": "The screenshot did not come back."}
        data = out.read_bytes()
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": f"Could not capture the screen: {exc}"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"image": base64.b64encode(data).decode("ascii"), "mime": mime,
            "bytes": len(data), "max_width": max_width}
