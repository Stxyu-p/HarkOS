#!/usr/bin/env python3
"""hark routing bench: does the voice model pick the right tool for a Thai utterance?

    python bench/routing.py --out bench/out/baseline.json
    python bench/routing.py --cases bench/cases.json --limit 5

Each case is one user sentence with the tool a competent routing table would pick. The bench mints
a real ephemeral token through ``glive_core.create_session`` (so the model, instruction, personas
and tool declarations are exactly the ones a live call gets), then sends the sentence as text over
the Live socket and records the first ``toolCall`` it makes.

Text-in only: no audio, no playback, no Hermes turn is started. Costs one short Live turn per case.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CATEGORIES = ("fact", "job", "monitor", "memory", "steer", "stop")
PER_CASE_TIMEOUT = 30.0
TURN_TIMEOUT = 20.0


def score(rows: list[dict]) -> dict:
    """Aggregate graded rows into accuracy, per-category accuracy and a confusion matrix."""
    total = len(rows)
    correct = sum(1 for r in rows if r["actual_tool"] == r["expected_tool"] and r.get("args_ok", True))
    hits: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    confusion: Counter = Counter()
    for r in rows:
        bucket = hits[r["category"]]
        bucket[1] += 1
        if r["actual_tool"] == r["expected_tool"] and r.get("args_ok", True):
            bucket[0] += 1
        else:
            confusion[(r["expected_tool"], r["actual_tool"])] += 1
    return {
        "total": total,
        "correct": correct,
        "accuracy": (correct / total) if total else 0.0,
        "by_category": {k: v[0] / v[1] for k, v in hits.items()},
        "confusion": dict(confusion),
    }


def load_cases(path: Path) -> list[dict]:
    """Read and validate the case file. A case names the tool a good routing table picks."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    for case in cases:
        missing = [k for k in ("id", "category", "utterance", "expected_tool") if not case.get(k)]
        if missing:
            raise ValueError(f"case {case.get('id', '?')} is missing {missing}")
        if case["category"] not in CATEGORIES:
            raise ValueError(f"case {case['id']} has unknown category {case['category']!r}")
    return cases


def args_ok(expected: dict, actual: dict) -> bool:
    """Every key the case pins must be present with that value; extra args are fine."""
    for key, want in (expected or {}).items():
        got = (actual or {}).get(key)
        if isinstance(want, str) and isinstance(got, str):
            if want.lower() not in got.lower():
                return False
        elif got != want:
            return False
    return True


async def ask_one(core, case: dict, ws_module) -> dict:
    """One Live turn: mint a token with the real setup, send the sentence, return the first tool call."""
    minted = await asyncio.to_thread(core.create_session, {})
    url = f"{minted['ws_url']}?access_token={minted['token']}"
    first: dict | None = None
    spoken: list[str] = []
    async with ws_module.connect(url, max_size=None, open_timeout=PER_CASE_TIMEOUT) as ws:
        await ws.send(json.dumps({"setup": {"model": f"models/{minted['model']}"}}))
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), TURN_TIMEOUT))
            if "setupComplete" in frame:
                break
        await ws.send(json.dumps({"realtimeInput": {"text": case["utterance"]}}))
        deadline = asyncio.get_running_loop().time() + TURN_TIMEOUT
        while asyncio.get_running_loop().time() < deadline:
            frame = json.loads(await asyncio.wait_for(ws.recv(), TURN_TIMEOUT))
            for call in (frame.get("toolCall") or {}).get("functionCalls") or []:
                if first is None:
                    first = call
                await ws.send(json.dumps({"toolResponse": {"functionResponses": [
                    {"id": call.get("id"), "name": call.get("name"), "response": {"result": "ok"}}]}}))
            text = ((frame.get("serverContent") or {}).get("outputTranscription") or {}).get("text")
            if text:
                spoken.append(text)
            if (frame.get("serverContent") or {}).get("turnComplete"):
                break
    return {
        "id": case["id"],
        "category": case["category"],
        "utterance": case["utterance"],
        "expected_tool": case["expected_tool"],
        "expected_args": case.get("expected_args") or {},
        "actual_tool": (first or {}).get("name") or "(none)",
        "actual_args": (first or {}).get("args") or {},
        "args_ok": args_ok(case.get("expected_args"), (first or {}).get("args")),
        "said": " ".join(spoken).strip()[:200],
    }



RETRY_HINTS = ("429", "1011", "quota", "resource_exhausted", "rate limit", "exceeded")


def retryable(exc: Exception) -> bool:
    """A per-minute rate limit is not a broken case: wait it out and ask again."""
    text = f"{type(exc).__name__} {exc}".lower()
    return any(hint in text for hint in RETRY_HINTS)


async def with_retries(make_coro, attempts: int = 6, base: float = 20.0):
    for attempt in range(1, attempts + 1):
        try:
            return await make_coro()
        except Exception as exc:
            if not retryable(exc) or attempt == attempts:
                raise
            wait = base * attempt
            print(f"     rate limited ({type(exc).__name__}) — waiting {wait:.0f}s, attempt {attempt}/{attempts}")
            await asyncio.sleep(wait)


def ask_one_rest(core, case: dict, model: str) -> dict:
    """Same setup, different transport: one generateContent call, first functionCall wins.

    The Live endpoint is the real target; this is the sanctioned proxy for when the key has no
    realtime quota left (see bench/README.md). Same instruction, same tool declarations.
    """
    import urllib.error
    import urllib.request

    settings = core.load_settings()
    setup, _routes = core.build_setup(settings, model=model, voice=settings["voice"],
                                      persona=settings.get("persona") or "hermes", context={})
    body = {
        "systemInstruction": setup.get("systemInstruction"),
        "tools": setup.get("tools"),
        "contents": [{"role": "user", "parts": [{"text": case["utterance"]}]}],
        "generationConfig": {"temperature": 0},
    }
    key, _src = core.resolve_api_key()
    url = f"{core.API_ROOT}/v1beta/models/{model}:generateContent"
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"{exc.code}: {detail}") from exc
    parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    calls = [p["functionCall"] for p in parts if p.get("functionCall")]
    first = calls[0] if calls else None
    said = " ".join(p["text"] for p in parts if p.get("text")).strip()
    return {
        "id": case["id"],
        "category": case["category"],
        "utterance": case["utterance"],
        "expected_tool": case["expected_tool"],
        "expected_args": case.get("expected_args") or {},
        "actual_tool": (first or {}).get("name") or "(none)",
        "actual_args": (first or {}).get("args") or {},
        "args_ok": args_ok(case.get("expected_args"), (first or {}).get("args")),
        "said": said[:200],
    }


async def run(cases: list[dict], delay: float, mode: str = "live", model: str = "") -> list[dict]:
    import websockets

    import glive_core as core

    rows = []
    for i, case in enumerate(cases, 1):
        try:
            if mode == "rest":
                row = await with_retries(
                    lambda: asyncio.to_thread(ask_one_rest, core, case, model or "gemini-3.5-flash"))
            else:
                row = await with_retries(lambda: ask_one(core, case, websockets))
        except Exception as exc:  # a broken case must not kill the run
            row = {"id": case["id"], "category": case["category"], "utterance": case["utterance"],
                   "expected_tool": case["expected_tool"], "expected_args": case.get("expected_args") or {},
                   "actual_tool": f"(error: {type(exc).__name__})", "actual_args": {}, "args_ok": False,
                   "said": str(exc)[:200]}
        rows.append(row)
        mark = "ok  " if row["actual_tool"] == row["expected_tool"] and row["args_ok"] else "MISS"
        print(f"{i:2}/{len(cases)} {mark} {row['id']:<22} want={row['expected_tool']:<20} got={row['actual_tool']}")
        if delay:
            await asyncio.sleep(delay)
    return rows


def adopt_settings(core, plugin_id: str) -> dict:
    """Measure the configuration the user actually calls with, not hark's untouched defaults.

    Copies ``plugins.entries.<plugin_id>.settings`` on top of hark's own settings for the run. The
    production path is untouched: this swaps the module-level ``load_settings`` the bench imports.
    """
    from hermes_cli.config import load_config_readonly

    cfg = load_config_readonly() or {}
    entry = (((cfg.get("plugins") or {}).get("entries") or {}).get(plugin_id) or {})
    settings = dict(entry.get("settings") or {})
    base = core.load_settings
    core.load_settings = lambda: {**base(), **{k: v for k, v in settings.items() if v is not None}}
    return settings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Route Thai voice utterances through the live hark model.")
    ap.add_argument("--cases", default=str(ROOT / "bench" / "cases.json"))
    ap.add_argument("--out", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between cases")
    ap.add_argument("--like", default="", metavar="PLUGIN_ID",
                    help="seed settings from plugins.entries.<PLUGIN_ID> (e.g. gemini-live)")
    ap.add_argument("--mode", default="live", choices=("live", "rest"),
                    help="live: the realtime endpoint (what a call uses); rest: generateContent proxy")
    ap.add_argument("--model", default="", help="model id for --mode rest (default gemini-3.5-flash)")
    args = ap.parse_args(argv)

    if args.like:
        import glive_core as core
        used = adopt_settings(core, args.like)
        print(f"settings from {args.like}: {json.dumps(used, ensure_ascii=False)}")

    cases = load_cases(Path(args.cases))
    if args.limit:
        cases = cases[: args.limit]
    rows = asyncio.run(run(cases, args.delay, args.mode, args.model))
    report = score(rows)
    report["rows"] = rows
    report["mode"] = args.mode
    report["model"] = args.model or ("gemini-3.5-flash" if args.mode == "rest" else "live")
    print(f"\naccuracy {report['correct']}/{report['total']} = {report['accuracy']:.1%}")
    for cat in CATEGORIES:
        if cat in report["by_category"]:
            print(f"  {cat:<8} {report['by_category'][cat]:.0%}")
    if report["confusion"]:
        print("  misses:")
        for (want, got), n in sorted(report["confusion"].items(), key=lambda kv: -kv[1]):
            print(f"    {want} -> {got}: {n}")
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
