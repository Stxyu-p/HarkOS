from __future__ import annotations

import pytest

from hark.agent.artifacts import MAX_ARTIFACT_BYTES, ArtifactRef, ArtifactStore


def _owner(*, child: str = "child-1") -> dict[str, str]:
    return {
        "parent_mission_id": "parent-1",
        "task_id": "task-1",
        "child_mission_id": child,
    }


def test_content_store_round_trips_and_deduplicates_immutable_bytes(tmp_path):
    store = ArtifactStore(base_dir=tmp_path / "artifacts")
    data = b"# Research\nPrimary source comparison.\n"

    first = store.put(
        data,
        **_owner(),
        filename="research.md",
        media_type="text/markdown",
    )
    second = store.put(
        data,
        **_owner(child="child-2"),
        filename="copy.md",
        media_type="text/markdown",
    )

    assert first.artifact_id != second.artifact_id
    assert first.sha256 == second.sha256
    assert first.size_bytes == len(data)
    assert store.read(first, **_owner()) == data
    assert store.read(second, **_owner(child="child-2")) == data
    blobs = [path for path in (tmp_path / "artifacts" / "blobs").rglob("*") if path.is_file()]
    assert len(blobs) == 1
    assert blobs[0].name == first.sha256


def test_content_store_rejects_foreign_owner_and_tampered_blob(tmp_path):
    store = ArtifactStore(base_dir=tmp_path / "artifacts")
    ref = store.put(b"evidence", **_owner(), filename="evidence.txt", media_type="text/plain")

    with pytest.raises(ValueError, match="owner"):
        store.read(ref, **_owner(child="other-child"))

    blob = store.blob_path(ref.sha256)
    blob.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="SHA-256"):
        store.read(ref, **_owner())


def test_content_store_enforces_artifact_size_and_rejects_non_bytes(tmp_path):
    store = ArtifactStore(base_dir=tmp_path / "artifacts")
    with pytest.raises(ValueError, match="byte limit"):
        store.put(
            b"x" * (MAX_ARTIFACT_BYTES + 1),
            **_owner(),
            filename="too-large.bin",
            media_type="application/octet-stream",
        )
    with pytest.raises(TypeError, match="bytes"):
        store.put(
            "not bytes",
            **_owner(),
            filename="wrong.txt",
            media_type="text/plain",
        )


@pytest.mark.parametrize("filename", ("../secret.txt", "folder/file.txt", r"folder\\file.txt", ".."))
def test_artifact_reference_rejects_path_like_filenames(filename):
    with pytest.raises(ValueError, match="filename"):
        ArtifactRef(
            artifact_id="art_0123456789abcdef0123456789abcdef",
            sha256="0" * 64,
            size_bytes=0,
            media_type="text/plain",
            filename=filename,
            parent_mission_id="parent-1",
            task_id="task-1",
            child_mission_id="child-1",
            created_at=1.0,
        )


def test_artifact_reference_round_trip_and_rejects_invalid_digest():
    ref = ArtifactRef(
        artifact_id="art_0123456789abcdef0123456789abcdef",
        sha256="a" * 64,
        size_bytes=12,
        media_type="application/json",
        filename="result.json",
        parent_mission_id="parent-1",
        task_id="task-1",
        child_mission_id="child-1",
        created_at=1.0,
    )
    assert ArtifactRef.from_dict(ref.to_dict()) == ref

    invalid = ref.to_dict()
    invalid["sha256"] = "../outside"
    with pytest.raises(ValueError, match="SHA-256"):
        ArtifactRef.from_dict(invalid)
