"""Immutable, content-addressed evidence blobs for bounded child missions.

Artifact bytes live in HARK's per-user data root. Ownership metadata remains in
MissionJournal; this module deliberately has no database and accepts no file paths.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import uuid
from typing import Any, Mapping, Optional

from hark_paths import resolve_user_paths

MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
MAX_ARTIFACTS_PER_CHILD = 10
MAX_ARTIFACT_BYTES_PER_CHILD = 5 * 1024 * 1024
_ARTIFACT_ID_RE = re.compile(r"^art_[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bounded_owner(name: str, value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    text = value.strip()
    if not text or len(text) > 128 or any(ord(char) < 32 for char in text):
        raise ValueError(f"{name} must be non-empty text of at most 128 characters")
    return text


@dataclass(frozen=True)
class ArtifactRef:
    """Opaque immutable pointer plus verified ownership and content metadata."""

    artifact_id: str
    sha256: str
    size_bytes: int
    media_type: str
    filename: str
    parent_mission_id: str
    task_id: str
    child_mission_id: str
    created_at: float
    schema_version: int = 1

    def __post_init__(self) -> None:
        artifact_id = str(self.artifact_id or "").strip()
        digest = str(self.sha256 or "").strip().lower()
        media_type = str(self.media_type or "").strip().lower()
        filename = str(self.filename or "").strip()
        if not _ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise ValueError("artifact ID is invalid")
        if not _SHA256_RE.fullmatch(digest):
            raise ValueError("artifact SHA-256 digest is invalid")
        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int):
            raise ValueError("artifact size_bytes must be an integer")
        if not 0 <= self.size_bytes <= MAX_ARTIFACT_BYTES:
            raise ValueError(f"artifact size exceeds {MAX_ARTIFACT_BYTES}-byte limit")
        if not _MEDIA_TYPE_RE.fullmatch(media_type):
            raise ValueError("artifact media type must be a valid MIME type")
        if (
            not filename or len(filename) > 120 or filename in {".", ".."}
            or any(char in filename for char in ("/", "\\", ":", "\x00"))
            or any(ord(char) < 32 or ord(char) == 127 for char in filename)
        ):
            raise ValueError("artifact filename must be a plain filename of at most 120 characters")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != 1
        ):
            raise ValueError("unsupported artifact reference schema version")
        created_at = self.created_at
        if isinstance(created_at, bool) or not isinstance(created_at, (int, float)) or not math.isfinite(created_at) or created_at <= 0:
            raise ValueError("artifact created_at must be a positive finite timestamp")

        object.__setattr__(self, "artifact_id", artifact_id)
        object.__setattr__(self, "sha256", digest)
        object.__setattr__(self, "media_type", media_type)
        object.__setattr__(self, "filename", filename)
        object.__setattr__(self, "parent_mission_id", _bounded_owner("parent mission ID", self.parent_mission_id))
        object.__setattr__(self, "task_id", _bounded_owner("task ID", self.task_id))
        object.__setattr__(self, "child_mission_id", _bounded_owner("child mission ID", self.child_mission_id))
        object.__setattr__(self, "created_at", float(created_at))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "artifact_id": self.artifact_id,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
            "filename": self.filename,
            "parent_mission_id": self.parent_mission_id,
            "task_id": self.task_id,
            "child_mission_id": self.child_mission_id,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "ArtifactRef":
        if not isinstance(payload, Mapping):
            raise ValueError("artifact reference payload must be a mapping")
        return cls(
            schema_version=payload.get("schema_version", 1),
            artifact_id=payload.get("artifact_id", ""),
            sha256=payload.get("sha256", ""),
            size_bytes=payload.get("size_bytes", -1),
            media_type=payload.get("media_type", ""),
            filename=payload.get("filename", ""),
            parent_mission_id=payload.get("parent_mission_id", ""),
            task_id=payload.get("task_id", ""),
            child_mission_id=payload.get("child_mission_id", ""),
            created_at=payload.get("created_at", 0),
        )


class ArtifactStore:
    """Store immutable content blobs addressed only by validated SHA-256 digests."""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self.root = (
            Path(base_dir).expanduser().resolve()
            if base_dir is not None
            else (resolve_user_paths().root / "artifacts").resolve()
        )
        self.blobs_dir = self.root / "blobs"
        self._lock = threading.RLock()

    @staticmethod
    def _secure_dir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or not path.is_dir():
            raise ValueError("artifact storage directory must be a real directory")
        try:
            path.chmod(0o700)
        except OSError:
            pass

    def blob_path(self, digest: str) -> Path:
        clean = str(digest or "").strip().lower()
        if not _SHA256_RE.fullmatch(clean):
            raise ValueError("artifact SHA-256 digest is invalid")
        return self.blobs_dir / clean[:2] / clean

    def _atomic_create_blob(self, path: Path, data: bytes) -> None:
        self._secure_dir(path.parent)
        fd, temp_name = tempfile.mkstemp(prefix=".artifact-", suffix=".tmp", dir=str(path.parent))
        temp = Path(temp_name)
        try:
            try:
                os.chmod(temp, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            # A hard-link publishes the complete temporary file atomically and
            # refuses to replace an existing content-addressed object.
            try:
                os.link(temp, path)
                try:
                    directory_fd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                except OSError:
                    pass
            except FileExistsError:
                if path.is_symlink() or not path.is_file():
                    raise ValueError("existing artifact blob is not a regular file")
                if path.stat().st_size != len(data):
                    raise ValueError("existing artifact blob failed size integrity verification")
                existing = path.read_bytes()
                if len(existing) != len(data) or _sha256(existing) != _sha256(data):
                    raise ValueError("existing artifact blob failed SHA-256 integrity verification")
            except OSError as exc:
                raise OSError(f"cannot atomically publish artifact blob: {exc}") from exc
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def put(
        self,
        data: bytes,
        *,
        parent_mission_id: str,
        task_id: str,
        child_mission_id: str,
        filename: str,
        media_type: str,
    ) -> ArtifactRef:
        if not isinstance(data, bytes):
            raise TypeError("artifact content must be bytes")
        if len(data) > MAX_ARTIFACT_BYTES:
            raise ValueError(f"artifact content exceeds {MAX_ARTIFACT_BYTES}-byte limit")
        digest = _sha256(data)
        ref = ArtifactRef(
            artifact_id=f"art_{uuid.uuid4().hex}",
            sha256=digest,
            size_bytes=len(data),
            media_type=media_type,
            filename=filename,
            parent_mission_id=parent_mission_id,
            task_id=task_id,
            child_mission_id=child_mission_id,
            created_at=time.time(),
        )
        path = self.blob_path(digest)
        with self._lock:
            if self.blobs_dir.is_symlink() or path.parent.is_symlink():
                raise ValueError("artifact storage path cannot contain symlink directories")
            if path.is_symlink():
                raise ValueError("artifact blob path cannot be a symlink")
            if path.is_file():
                if path.stat().st_size != len(data):
                    raise ValueError("existing artifact blob failed size integrity verification")
                existing = path.read_bytes()
                if len(existing) != len(data) or _sha256(existing) != digest:
                    raise ValueError("existing artifact blob failed SHA-256 integrity verification")
            else:
                self._atomic_create_blob(path, data)
        return ref

    def read(
        self,
        ref: ArtifactRef,
        *,
        parent_mission_id: str,
        task_id: str,
        child_mission_id: str,
    ) -> bytes:
        if not isinstance(ref, ArtifactRef):
            raise TypeError("artifact read requires a validated ArtifactRef")
        expected = (
            _bounded_owner("parent mission ID", parent_mission_id),
            _bounded_owner("task ID", task_id),
            _bounded_owner("child mission ID", child_mission_id),
        )
        actual = (ref.parent_mission_id, ref.task_id, ref.child_mission_id)
        if actual != expected:
            raise ValueError("artifact owner identity does not match the requested mission lineage")
        path = self.blob_path(ref.sha256)
        try:
            if self.blobs_dir.is_symlink() or path.parent.is_symlink() or path.is_symlink():
                raise ValueError("artifact storage path cannot contain symlink entries")
            root = self.blobs_dir.resolve()
            resolved = path.resolve(strict=True)
            if root not in resolved.parents or resolved.is_symlink():
                raise ValueError("artifact blob path escapes the content store")
            stat_result = resolved.stat()
            if stat_result.st_size != ref.size_bytes or stat_result.st_size > MAX_ARTIFACT_BYTES:
                raise ValueError("artifact blob size does not match its reference")
            data = resolved.read_bytes()
        except FileNotFoundError as exc:
            raise ValueError("artifact blob is missing") from exc
        if len(data) != ref.size_bytes:
            raise ValueError("artifact blob size does not match its reference")
        if _sha256(data) != ref.sha256:
            raise ValueError("artifact blob SHA-256 integrity check failed")
        return data
