"""The baseline summary must count what really happened in the log."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))

from score_call import summarize


def _row(ts, event, **kw):
    return {"ts": ts, "event": event, **kw}


ROWS = [
    _row("2026-12-06T10:00:00+07:00", "turn.end", ms=1000, first_audio_ms=100),
    _row("2026-12-06T10:00:01+07:00", "turn.end", ms=3000),
    _row("2026-12-06T10:00:02+07:00", "tool.start", tool="read_file"),
    _row("2026-12-06T10:00:03+07:00", "tool.start", tool="read_file"),
    _row("2026-12-06T10:00:04+07:00", "tool.end", tool="read_file", status="ok", ms=20),
    _row("2026-12-06T10:00:05+07:00", "tool.end", tool="read_file", status="error", ms=40),
    _row("2026-12-06T10:00:06+07:00", "job.start", job="a"),
    _row("2026-12-06T10:00:07+07:00", "job.start", job="b"),
    _row("2026-12-06T10:00:08+07:00", "job.end", job="a", status="done", ms=5),
    _row("2026-12-06T10:00:09+07:00", "job.end", job="a", status="done", ms=5),
    _row("2026-12-06T11:00:00+07:00", "tool.start", tool="shell"),
]


def test_summary_counts_errors_detail_and_duplicate_jobs():
    s = summarize(ROWS, "2026-12-06 09:00", "2026-12-06 10:59")

    assert s["turns"]["count"] == 2
    assert s["turns"]["no_first_audio"] == 1
    assert s["first_audio_ms"]["median"] == 100
    assert s["tools"]["calls"] == 2
    assert s["tools"]["errors"] == 1
    assert s["tools"]["error_rate"] == 0.5
    assert s["tools"]["errors_without_detail"] == 1
    assert s["tools"]["errors_by_tool"] == {"read_file": 1}
    assert s["jobs"] == {"started": 2, "ended": 2, "duplicate_end": 1,
                         "started_without_end": 1, "failed": 0}


def test_window_excludes_rows_outside_it():
    assert summarize(ROWS, "2026-12-06 10:59")["tools"]["calls"] == 1


def test_postconditions_count_a_verified_action_and_a_wrong_target():
    rows = [
        _row("2026-12-06T10:00:00+07:00", "tool.end", tool="act", status="ok", verified=True),
        _row("2026-12-06T10:00:01+07:00", "tool.end", tool="act", status="ok", verified=False),
        _row("2026-12-06T10:00:02+07:00", "tool.end", tool="read_file", status="ok"),
    ]
    s = summarize(rows, "2026-12-06 09:00")["postconditions"]

    assert s["checked"] == 2 and s["unchanged_after_action"] == 1
    assert s["wrong_target_rate"] == 0.5


def test_recovery_only_counts_the_same_tool_succeeding_after_it_failed():
    rows = [
        _row("2026-12-06T10:00:00+07:00", "tool.end", tool="read_file", status="error"),
        _row("2026-12-06T10:00:01+07:00", "tool.end", tool="shell", status="ok"),
        _row("2026-12-06T10:00:02+07:00", "tool.end", tool="read_file", status="ok"),
        _row("2026-12-06T10:00:03+07:00", "tool.end", tool="ask_web", status="error"),
    ]
    s = summarize(rows, "2026-12-06 09:00")["postconditions"]

    assert s["errors"] == 2 and s["errors_retried_successfully"] == 1
    assert s["recovery_rate"] == 0.5
