from __future__ import annotations

import json
import os
import zipfile

import pytest

from hark.agent.continuity import CallContinuityStore

from hark_privacy import activity_manifest, delete_activity, export_activity, sanitize_event_log


def test_sanitize_event_log_removes_payloads_and_unknown_fields_atomically(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text(
        json.dumps({
            "ts": "2026-12-07T12:00:00+07:00",
            "event": "tool.call",
            "tool": "write_file",
            "args": {"content": "private-value"},
            "detail": "also-private",
            "unexpected": "must-not-survive",
            "ms": 12,
        }) + "\n",
        encoding="utf-8",
    )

    assert sanitize_event_log(path) == 1
    row = json.loads(path.read_text(encoding="utf-8"))
    assert row == {
        "ts": "2026-12-07T12:00:00+07:00",
        "event": "tool.call",
        "tool": "write_file",
        "ms": 12,
    }
    assert "private-value" not in path.read_text(encoding="utf-8")


def test_sanitize_event_log_drops_malformed_rows(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"event":"ok"}\nnot-json-secret\n', encoding="utf-8")

    assert sanitize_event_log(path) == 1
    assert path.read_text(encoding="utf-8") == '{"event":"ok"}\n'


def test_activity_export_includes_only_named_regular_files(tmp_path):
    events = tmp_path / "events.jsonl"
    continuity = tmp_path / "sessions.jsonl"
    events.write_text('{"event":"tool.end"}\n', encoding="utf-8")
    continuity.write_text('{"summary":"private call"}\n', encoding="utf-8")

    files = [("events.jsonl", events), ("sessions.jsonl", continuity)]
    archive_bytes = export_activity(files)
    assert {item["name"] for item in activity_manifest(files)} == {"events.jsonl", "sessions.jsonl"}
    archive_path = tmp_path / "export.zip"
    archive_path.write_bytes(archive_bytes)
    with zipfile.ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == {"events.jsonl", "sessions.jsonl", "README.txt"}
        assert "private call" in archive.read("sessions.jsonl").decode()


def test_delete_activity_removes_only_explicit_activity_files(tmp_path):
    events = tmp_path / "events.jsonl"
    config = tmp_path / "config.json"
    events.write_text("event", encoding="utf-8")
    config.write_text("keep", encoding="utf-8")

    deleted, byte_count = delete_activity([("events.jsonl", events)])

    assert deleted == ["events.jsonl"]
    assert byte_count == 5
    assert not events.exists()
    assert config.read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits are not enforced on Windows")
def test_continuity_store_file_is_owner_only(tmp_path):
    path = tmp_path / "sessions.jsonl"
    CallContinuityStore(store_path=path).record_digest("private summary")

    assert path.stat().st_mode & 0o077 == 0
