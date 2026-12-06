#!/usr/bin/env python3
"""Score a real voice call from the log, because the live model cannot be tested over text.

Every tool the voice chooses is written to the profile's event log by the plugin backend:

    {"ts": "...", "event": "tool.start", "tool": "recall_memory", "args": "{...}", "job": "d1"}
    {"ts": "...", "event": "job.end", "job": "d1", "status": "complete", "ms": 4210}

The human line ``hark: tool call <name> {...}`` is still read as a fallback.

Say the scripted phrases on a call, then:

    python bench/score_call.py --since "2026-12-05 00:40"
    python bench/score_call.py --since "2026-12-05 00:40" --script fact-disk,mem-font,stop-now

``--script`` compares what was heard, in order, against bench/cases.json.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[^\n]*?"
                  r"(?P<plugin>[\w-]+): tool call (?P<name>\S+) ?(?P<args>.*)$")


def _home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def calls(events: Path, log: Path, since: str) -> list[dict]:
    """Every tool the voice chose after ``since``, from the JSON event log when it exists."""
    found: list[dict] = []
    if events.exists():
        for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("event") != "tool.start" or _ts(row.get("ts")) < _ts(since):
                continue
            found.append({"ts": str(row.get("ts", "")), "name": row.get("tool", ""),
                          "args": str(row.get("args", ""))[:160], "job": row.get("job", "")})
    if found or not log.exists():
        return found
    out = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LINE.search(line)
        if m and m.group("ts") >= since:
            out.append({"ts": m.group("ts"), "plugin": m.group("plugin"), "name": m.group("name"),
                        "args": m.group("args")[:160]})
    return out


def durations(events: Path, since: str) -> list[str]:
    """How long each job took, straight from the job.end events."""
    if not events.exists():
        return []
    out = []
    for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("event") == "job.end" and _ts(row.get("ts")) >= _ts(since):
            out.append(f"  job {row.get('job', '?')}: {row.get('status', '?')} in {row.get('ms', 0)} ms")
    return out


def _ts(value: object) -> str:
    """Compare timestamps as text: the log writes ISO 'T', the CLI takes a space."""
    return str(value or "").replace("T", " ")[:19]


def _pct(values: list[float], q: float) -> float:
    """Nearest-rank percentile, so a small sample still reports a real value."""
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def _postconditions(ends: list[dict]) -> dict:
    """Did the tool prove its effect, and did a failure get followed by a success?"""
    verified = [r for r in ends if isinstance(r.get("verified"), bool)]
    unchanged = [r for r in verified if r.get("verified") is False]
    # A retry is the same tool failing, then succeeding: any later success proves nothing.
    failed = [i for i, r in enumerate(ends) if str(r.get("status") or "ok") != "ok"]
    recovered = 0
    for i in failed:
        tool = ends[i].get("tool")
        if any(str(ends[j].get("status") or "ok") == "ok" and ends[j].get("tool") == tool
               for j in range(i + 1, len(ends))):
            recovered += 1
    return {
        "checked": len(verified),
        "unchanged_after_action": len(unchanged),
        "wrong_target_rate": round(len(unchanged) / len(verified), 3) if verified else 0.0,
        "errors": len(failed),
        "errors_retried_successfully": recovered,
        "recovery_rate": round(recovered / len(failed), 3) if failed else 0.0,
    }


def summarize(rows: list[dict], since: str = "", until: str = "") -> dict:
    """Aggregate one real call window, so a change has a number to move."""
    rows = [r for r in rows
            if _ts(r.get("ts")) >= _ts(since) and (not until or _ts(r.get("ts")) <= _ts(until))]
    pick = lambda name: [r for r in rows if r.get("event") == name]
    nums = lambda items, key: [v for v in (r.get(key) for r in items) if isinstance(v, (int, float))]

    turns, starts, ends = pick("turn.end"), pick("tool.start"), pick("tool.end")
    jobs_in, jobs_out = pick("job.start"), pick("job.end")
    turn_ms, first_ms = nums(turns, "ms"), nums(turns, "first_audio_ms")
    tool_ms = nums(ends, "ms")
    failed = [r for r in ends if str(r.get("status") or "ok") != "ok"]
    by_name: dict[str, int] = {}
    for r in starts:
        by_name[str(r.get("tool", "?"))] = by_name.get(str(r.get("tool", "?")), 0) + 1
    job_ids = [str(r.get("job", "")) for r in jobs_out]
    started_ids = [str(r.get("job", "")) for r in jobs_in]

    return {
        "window": {"since": since or (str(rows[0].get("ts", "")) if rows else ""),
                   "until": until or (str(rows[-1].get("ts", "")) if rows else "")},
        "turns": {"count": len(turns), "median_ms": _pct(turn_ms, 0.5), "p90_ms": _pct(turn_ms, 0.9),
                  "no_first_audio": len(turns) - len(first_ms)},
        "first_audio_ms": {"median": _pct(first_ms, 0.5), "p90": _pct(first_ms, 0.9)},
        "tools": {"calls": len(starts), "errors": len(failed), "error_rate": round(len(failed) / len(starts), 3) if starts else 0.0,
                  "errors_without_detail": sum(1 for r in failed if not r.get("detail")),
                  "errors_by_tool": dict(sorted(Counter(str(r.get("tool", "?")) for r in failed).items())),
                  "median_ms": _pct(tool_ms, 0.5), "p90_ms": _pct(tool_ms, 0.9), "by_name": by_name},
        "postconditions": _postconditions(ends),
        "jobs": {"started": len(jobs_in), "ended": len(jobs_out),
                 "duplicate_end": len(job_ids) - len(set(job_ids)),
                 "started_without_end": len(set(started_ids) - set(job_ids)),
                 "failed": sum(1 for r in jobs_out if str(r.get("status")) not in ("ok", "done", "complete"))},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score the tool choices of a real hark call.")
    ap.add_argument("--events", default=str(_home() / "hark" / "events.jsonl"))
    ap.add_argument("--log", default=str(_home() / "logs" / "agent.log"))
    ap.add_argument("--since", required=True, help="timestamp, e.g. '2026-12-05 00:40'")
    ap.add_argument("--until", default="", help="optional end of the window")
    ap.add_argument("--summary", action="store_true", help="aggregate the window instead of listing calls")
    ap.add_argument("--out", default="", help="write the summary JSON here")
    ap.add_argument("--script", default="", help="comma-separated case ids spoken in that order")
    args = ap.parse_args(argv)

    if args.summary:
        rows: list[dict] = []
        events = Path(args.events)
        if events.exists():
            for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
        summary = summarize(rows, args.since, args.until)
        text = json.dumps(summary, ensure_ascii=False, indent=2)
        print(text)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        return 0

    found = calls(Path(args.events), Path(args.log), args.since)
    if not found:
        print(f"no tool calls after {args.since} — was the call on a profile whose log this is?")
        return 1
    for i, c in enumerate(found, 1):
        print(f"{i:2}. {c['ts']}  {c['name']:<20} {c['args']}")

    for line in durations(Path(args.events), args.since):
        print(line)

    if args.script:
        cases = {c["id"]: c for c in json.loads((ROOT / "bench" / "cases.json").read_text(encoding="utf-8"))["cases"]}
        wanted = [i.strip() for i in args.script.split(",") if i.strip()]
        hits = 0
        print("\nexpected vs heard:")
        for i, case_id in enumerate(wanted):
            case = cases.get(case_id)
            if not case:
                print(f"  ?  {case_id}: not in cases.json")
                continue
            heard = found[i]["name"] if i < len(found) else "(nothing)"
            ok = heard == case["expected_tool"]
            hits += ok
            print(f"  {'ok ' if ok else 'MISS'} {case_id:<14} want={case['expected_tool']:<18} heard={heard}")
        print(f"\naccuracy {hits}/{len(wanted)} = {hits / max(len(wanted), 1):.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
