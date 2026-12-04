#!/usr/bin/env python3
"""Score a real voice call from the log, because the live model cannot be tested over text.

Every tool the voice chooses is written to the Hermes log by the plugin backend:

    hark: tool call recall_memory {"query": "ฟอนต์"}

Say the scripted phrases on a call, then:

    python bench/score_call.py --since "2026-12-05 00:40"
    python bench/score_call.py --since "2026-12-05 00:40" --script fact-disk,mem-font,stop-now

``--script`` compares what was heard, in order, against bench/cases.json.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LINE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})[^\n]*?"
                  r"(?P<plugin>[\w-]+): tool call (?P<name>\S+) ?(?P<args>.*)$")


def calls(log: Path, since: str) -> list[dict]:
    out = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LINE.search(line)
        if m and m.group("ts") >= since:
            out.append({"ts": m.group("ts"), "plugin": m.group("plugin"), "name": m.group("name"),
                        "args": m.group("args")[:160]})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score the tool choices of a real hark call.")
    ap.add_argument("--log", default=str(Path.home() / "AppData" / "Local" / "hermes" / "logs" / "agent.log"))
    ap.add_argument("--since", required=True, help="timestamp, e.g. '2026-12-05 00:40'")
    ap.add_argument("--script", default="", help="comma-separated case ids spoken in that order")
    args = ap.parse_args(argv)

    found = calls(Path(args.log), args.since)
    if not found:
        print(f"no tool calls after {args.since} — was the call on a profile whose log this is?")
        return 1
    for i, c in enumerate(found, 1):
        print(f"{i:2}. {c['ts']}  {c['name']:<20} {c['args']}")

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
