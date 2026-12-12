"""Privacy controls for HARK-owned local activity artifacts.

Only explicitly enumerated HARK activity files are exported or deleted. Provider-owned
memory and conversation databases are intentionally outside this module's scope.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Iterable

MAX_EXPORT_BYTES = 20 * 1024 * 1024
_EVENT_FIELDS = frozenset({
    "ts", "event", "tool", "status", "code", "ms", "first_audio_ms",
    "tool_wait_ms", "job", "session", "verified",
})


def sanitize_event_log(path: Path) -> int:
    """Atomically strip historical payload/detail fields; keep metadata needed for continuity."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        return 0
    try:
        original = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        raise
    clean_lines: list[str] = []
    removed = 0
    for line in original:
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            removed += 1
            continue
        if not isinstance(row, dict):
            removed += 1
            continue
        safe = {key: value for key, value in row.items() if key in _EVENT_FIELDS}
        if len(safe) != len(row):
            removed += 1
        clean_lines.append(json.dumps(safe, ensure_ascii=False, separators=(",", ":")))
    if removed == 0:
        return 0
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            temp_name = handle.name
            handle.write("".join(line + "\n" for line in clean_lines))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, path)
        return removed
    except OSError:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        raise


def _regular_files(files: Iterable[tuple[str, Path]]) -> list[tuple[str, Path, int]]:
    result = []
    for name, raw_path in files:
        path = Path(raw_path)
        try:
            if path.is_symlink() or not path.is_file():
                continue
            size = path.stat().st_size
        except OSError:
            continue
        result.append((name, path, size))
    return result


def activity_manifest(files: Iterable[tuple[str, Path]]) -> list[dict[str, int | str]]:
    return [{"name": name, "size_bytes": size} for name, _path, size in _regular_files(files)]


def export_activity(files: Iterable[tuple[str, Path]]) -> bytes:
    selected = _regular_files(files)
    total = sum(size for _name, _path, size in selected)
    if total > MAX_EXPORT_BYTES:
        raise ValueError("Activity export exceeds the 20 MB safety limit.")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, path, _size in selected:
            archive.write(path, arcname=name)
        archive.writestr(
            "README.txt",
            "HARK local activity export\n\n"
            "Included: HARK-owned event metadata and local Call Continuity digests, when present.\n"
            "Excluded: settings/configuration, API keys, conversation history, and external "
            "memory-provider records (for example, MemCore journal copies).\n"
            "This archive may contain personal task summaries and file paths. Store it securely.\n",
        )
    return output.getvalue()


def delete_activity(files: Iterable[tuple[str, Path]]) -> tuple[list[str], int]:
    deleted: list[str] = []
    total = 0
    for name, path, size in _regular_files(files):
        try:
            path.unlink()
        except OSError:
            continue
        deleted.append(name)
        total += size
    return deleted, total
