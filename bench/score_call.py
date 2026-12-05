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
            if row.get("event") != "tool.start" or str(row.get("ts", "")) < since:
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
        if row.get("event") == "job.end" and str(row.get("ts", "")) >= since:
            out.append(f"  job {row.get('job', '?')}: {row.get('status', '?')} in {row.get('ms', 0)} ms")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score the tool choices of a real hark call.")
    ap.add_argument("--events", default=str(_home() / "hark" / "events.jsonl"))
    ap.add_argument("--log", default=str(_home() / "logs" / "agent.log"))
    ap.add_argument("--since", required=True, help="timestamp, e.g. '2026-12-05 00:40'")
    ap.add_argument("--script", default="", help="comma-separated case ids spoken in that order")
    args = ap.parse_args(argv)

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
