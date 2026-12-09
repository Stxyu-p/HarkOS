#!/usr/bin/env python3
"""Audio-faithful 30-prompt Thai routing benchmark for Hark Wave 1.

Synthesizes each Thai utterance in ``bench/cases_wave1.json`` via ``edge-tts`` -> 16 kHz mono PCM16
(cached in ``bench/.pcm_cache/``), streams the audio into a headless ``gemini-4-live`` WebSocket
session using ``hark_core.create_session()``, captures the first tool call, and writes a detailed
JSON report (``bench/wave1-report.json``).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from collections import Counter, defaultdict
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import sys
import time
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hark_core  # noqa: E402

BASELINE_SCHEMA_CHARS = 15974
PCM_CACHE = ROOT / "bench" / ".pcm_cache"
DEFAULT_CASES = ROOT / "bench" / "cases_wave1.json"
DEFAULT_VOICE = "th-TH-NiwatNeural"


def _portable_path_text(value: str) -> str:
    """Replace machine-absolute paths with repo-relative portable placeholders."""
    is_windows_abs = (
        (len(value) >= 3 and value[0].isalpha() and value[1] == ":" and value[2] in "\\/")
        or value.startswith("\\\\")
    )
    if is_windows_abs:
        path = PureWindowsPath(value)
        anchors = (
            (PureWindowsPath(str(ROOT)), "."),
            (PureWindowsPath(str(ROOT.parent)), ".."),
            (PureWindowsPath(str(Path.home())), "~"),
        )
        for anchor, prefix in anchors:
            try:
                rel = path.relative_to(anchor)
            except ValueError:
                continue
            rel_text = rel.as_posix()
            if rel_text == ".":
                return prefix
            return rel_text if prefix == "." else f"{prefix}/{rel_text}"
        tail = "/".join(part for part in path.parts[1:] if part not in ("\\", "/"))
        return f"<abs>/{tail}" if tail else "<abs>"

    if value.startswith("/") and not value.startswith("//"):
        path = PurePosixPath(value)
        root_posix = ROOT.as_posix()
        # On Windows, ROOT.as_posix() still carries a drive prefix (C:/...);
        # strip it from both sides so POSIX-shaped absolute paths can match.
        root_text = root_posix[2:] if len(root_posix) >= 2 and root_posix[1] == ":" else root_posix
        root = PurePosixPath(root_text)
        home_text = Path.home().as_posix()
        home_text = home_text[2:] if len(home_text) >= 2 and home_text[1] == ":" else home_text
        anchors = (
            (root, "."),
            (root.parent, ".."),
            (PurePosixPath(home_text), "~"),
        )
        for anchor, prefix in anchors:
            try:
                rel = path.relative_to(anchor)
            except ValueError:
                continue
            rel_text = rel.as_posix()
            if rel_text == ".":
                return prefix
            return rel_text if prefix == "." else f"{prefix}/{rel_text}"
        tail = "/".join(part for part in path.parts if part != "/")
        return f"<abs>/{tail}" if tail else "<abs>"

    return value


def _portable_report_value(value: Any) -> Any:
    """Recursively make path-like strings in a report portable across machines."""
    if isinstance(value, dict):
        return {key: _portable_report_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_portable_report_value(item) for item in value]
    if isinstance(value, str):
        return _portable_path_text(value)
    return value


async def _ensure_pcm16(case_id: str, text: str, voice: str = DEFAULT_VOICE) -> bytes:
    """Synthesize and cache 16 kHz mono 16-bit PCM audio for one Thai utterance."""
    PCM_CACHE.mkdir(parents=True, exist_ok=True)
    pcm_path = PCM_CACHE / f"{case_id}.pcm"
    if pcm_path.is_file() and pcm_path.stat().st_size > 1000:
        return pcm_path.read_bytes()

    import edge_tts

    mp3_path = PCM_CACHE / f"{case_id}.mp3"
    comm = edge_tts.Communicate(text, voice)
    await comm.save(str(mp3_path))

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to convert edge-tts MP3 into 16 kHz PCM16.")
    proc = subprocess.run(
        [ffmpeg, "-y", "-i", str(mp3_path), "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(pcm_path)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg conversion failed for {case_id}: {proc.stderr[:240]}")
    try:
        mp3_path.unlink(missing_ok=True)
    except OSError:
        pass
    return pcm_path.read_bytes()


async def _run_one_case(case: dict[str, Any], *, timeout_s: float = 20.0) -> dict[str, Any]:
    import websockets

    pcm = await _ensure_pcm16(case["id"], case["utterance"])

    got_tool: Optional[str] = None
    got_args: dict[str, Any] = {}
    transcript = ""
    err = ""
    t0 = time.monotonic()

    for attempt in range(2):
        got_tool = None
        got_args = {}
        transcript = ""
        err = ""
        try:
            session = hark_core.create_session({"persona": "mika"})
            ws_url = f"{session['ws_url']}?access_token={session['token']}"
            async with websockets.connect(ws_url, open_timeout=12, close_timeout=4, max_size=4 * 1024 * 1024) as ws:
                # Constrained ephemeral token already carries bidiGenerateContentSetup; send model-only setup.
                await ws.send(json.dumps({"setup": {"model": f"models/{session['model']}"}}))
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=12.0)
                    msg = json.loads(raw)
                    if "setupComplete" in msg:
                        break

                # Stream 16 kHz PCM16 in 100ms chunks (3200 bytes) using the exact engine wire format
                # (realtimeInput.audio), followed by 1.2s trailing silence for endpointing.
                chunk_sz = 3200
                for i in range(0, len(pcm), chunk_sz):
                    chunk = pcm[i : i + chunk_sz]
                    await ws.send(json.dumps({
                        "realtimeInput": {
                            "audio": {
                                "data": base64.b64encode(chunk).decode("ascii"),
                                "mimeType": "audio/pcm;rate=16000",
                            }
                        }
                    }))
                    await asyncio.sleep(0.05)

                silence = b"\x00" * 3200
                for _ in range(12):
                    await ws.send(json.dumps({
                        "realtimeInput": {
                            "audio": {
                                "data": base64.b64encode(silence).decode("ascii"),
                                "mimeType": "audio/pcm;rate=16000",
                            }
                        }
                    }))
                    await asyncio.sleep(0.05)
                await ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))

                deadline = time.monotonic() + timeout_s
                while time.monotonic() < deadline:
                    rem = max(0.5, deadline - time.monotonic())
                    raw = await asyncio.wait_for(ws.recv(), timeout=rem)
                    msg = json.loads(raw)
                    tc = msg.get("toolCall")
                    if isinstance(tc, dict) and tc.get("functionCalls"):
                        fc = tc["functionCalls"][0]
                        got_tool = str(fc.get("name") or "")
                        got_args = dict(fc.get("args") or {})
                        break
                    sc = msg.get("serverContent")
                    if isinstance(sc, dict):
                        it = sc.get("inputTranscription")
                        if isinstance(it, dict) and it.get("text"):
                            transcript += str(it["text"])
                        if sc.get("turnComplete") and got_tool is None:
                            break
            break
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            if attempt == 0:
                await asyncio.sleep(1.5)

    exp_tool = str(case["expected_tool"])
    exp_args = case.get("expected_args") or {}
    tool_ok = got_tool == exp_tool
    args_ok = all(str(got_args.get(k, "")).lower() == str(v).lower() for k, v in exp_args.items()) if tool_ok else False
    passed = bool(tool_ok and args_ok)

    return {
        "id": case["id"],
        "category": case["category"],
        "utterance": case["utterance"],
        "heard": transcript.strip(),
        "expected_tool": exp_tool,
        "expected_args": exp_args,
        "got_tool": got_tool,
        "got_args": got_args,
        "passed": passed,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        "error": err,
    }


async def run_benchmark(cases_path: Path, out_path: Path, limit: Optional[int] = None) -> dict[str, Any]:
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    if limit:
        cases = cases[:limit]

    orig_load = hark_core.load_settings
    settings = {**orig_load(), "browser_tools": True, "screen_look": True}
    catalog = hark_core.tool_catalog(settings)
    schema_chars = sum(len(json.dumps(t["declaration"], ensure_ascii=False)) for t in catalog)
    reduction_pct = round((1.0 - (schema_chars / BASELINE_SCHEMA_CHARS)) * 100.0, 1)

    hark_core.load_settings = lambda: dict(settings)
    results: list[dict[str, Any]] = []
    try:
        for idx, case in enumerate(cases, start=1):
            res = await _run_one_case(case)
            results.append(res)
            mark = "PASS" if res["passed"] else "FAIL"
            print(f"[{idx:02d}/{len(cases):02d}] {mark} {case['id']} ({case['category']}): exp={case['expected_tool']} got={res['got_tool']} ({res['elapsed_ms']}ms)")
    finally:
        hark_core.load_settings = orig_load

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    accuracy = round(passed / total, 4) if total else 0.0

    by_cat: dict[str, dict[str, Any]] = {}
    cat_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    confusion: dict[str, dict[str, int]] = defaultdict(lambda: Counter())
    for r in results:
        cat_groups[r["category"]].append(r)
        confusion[r["expected_tool"]][str(r["got_tool"] or "NONE")] += 1
    for cat, rows in sorted(cat_groups.items()):
        p = sum(1 for r in rows if r["passed"])
        by_cat[cat] = {"passed": p, "total": len(rows), "accuracy": round(p / len(rows), 4)}

    report = {
        "model": settings.get("model", hark_core.DEFAULT_MODEL),
        "harness": "gemini-4-live-websocket-edge-tts-pcm16",
        "total": total,
        "passed": passed,
        "accuracy": accuracy,
        "active_tools_count": len(catalog),
        "schema_chars": schema_chars,
        "baseline_schema_chars": BASELINE_SCHEMA_CHARS,
        "schema_reduction_pct": reduction_pct,
        "by_category": by_cat,
        "confusion_matrix": {k: dict(v) for k, v in confusion.items()},
        "results": [_portable_report_value(result) for result in results],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nAccuracy: {passed}/{total} ({accuracy * 100:.1f}%) | Schema: {schema_chars} chars (-{reduction_pct}%)")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Hark Wave 1 audio-faithful 30-prompt Thai routing benchmark")
    ap.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "wave1-report.json")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    asyncio.run(run_benchmark(args.cases, args.out, limit=args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
