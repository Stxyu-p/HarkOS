"""hark for Hermes — agent half.

The call itself lives in the Desktop pane (``desktop/plugin.js``) and the web dashboard tab
(``dashboard/``); both reach ``dashboard/plugin_api.py`` for the session token and server tools.
This half adds ``hermes hark`` for setup checks from a terminal.
"""

from __future__ import annotations

import json


def _core():
    # Imported on use: `hermes --help` loads every plugin, and this half only needs the core
    # when a `hermes hark` command actually runs.
    from . import hark_core
    return hark_core


def _doctor(_args) -> int:
    core = _core()
    key, source = core.resolve_api_key()
    settings = core.load_settings()
    print(f"hark plugin {core.VERSION}")
    if not key:
        print("✗ No Gemini API key. Set one with:  hermes config set GEMINI_LIVE_API_KEY <key>")
        print("  (or add it in Desktop → Settings → Plugins → hark). Get a key at aistudio.google.com/apikey")
        return 1
    print(f"✓ API key found ({source})")
    try:
        models = core.list_live_models(key)
    except core.GeminiApiError as exc:
        print(f"✗ Could not list models: {exc}")
        return 1
    ids = [m["id"] for m in models]
    print(f"✓ {len(ids)} Live models available: {', '.join(ids)}")
    if settings["model"] not in ids:
        print(f"! Configured model {settings['model']!r} is not in that list; calls may fail.")
    try:
        session = core.create_session({})
    except core.GeminiApiError as exc:
        print(f"✗ Could not mint a session token: {exc}")
        return 1
    print(f"✓ Session token minted for {session['model']} ({session['voice']}, persona {session['persona']}),"
          f" {len(session['tools'])} tools")
    print(f"  memory: {core.status()['memory_provider']}; thread control "
          f"{'on' if settings['thread_control'] else 'off'}; system checks "
          f"{'on' if settings['system_checks'] else 'off'}")
    return 0


def _models(args) -> int:
    core = _core()
    key, _ = core.resolve_api_key()
    if not key:
        print("No Gemini API key set.")
        return 1
    models = core.list_live_models(key, include_all=getattr(args, "all", False))
    if getattr(args, "json", False):
        print(json.dumps(models, indent=2))
    else:
        for m in models:
            print(f"{m['id']:<48} {m['label']}")
    return 0


def _events(args) -> int:
    """What the voice actually did on real calls, newest last, straight from the event log."""
    core = _core()
    path = core._home() / "hark" / "events.jsonl"
    if not path.exists():
        print(f"No events yet ({path}). They are written once a call runs on this build.")
        return 1
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if getattr(args, "since", "") and str(row.get("ts", "")) < args.since:
            continue
        if getattr(args, "event", "") and row.get("event") != args.event:
            continue
        rows.append(row)
    rows = rows[-max(1, int(getattr(args, "tail", 40) or 40)):]
    if getattr(args, "json", False):
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for row in rows:
        ms = f"{row.get('ms')} ms" if row.get("ms") else ""
        print(f"{row.get('ts', '')}  {row.get('event', ''):<10} {row.get('tool', ''):<20} "
              f"{row.get('status', ''):<8} {ms:<8} {row.get('job', '')}")
    return 0


def _score(args) -> int:
    """Run the real-call scorecard: bench/score_call.py over this profile's event log."""
    import subprocess
    import sys
    from pathlib import Path

    script = Path(__file__).resolve().parent / "bench" / "score_call.py"
    if not script.exists():
        print(f"bench/score_call.py is missing beside the plugin ({script.parent}).")
        return 2
    argv = [sys.executable, str(script), "--since", args.since]
    if getattr(args, "script_ids", ""):
        argv += ["--script", args.script_ids]
    return subprocess.call(argv)


def _dispatch(args) -> int:
    sub = getattr(args, "hark_command", None)
    if sub == "models":
        return _models(args)
    if sub == "events":
        return _events(args)
    if sub == "score":
        return _score(args)
    return _doctor(args)


def _setup(parser) -> None:
    subs = parser.add_subparsers(dest="hark_command")
    subs.add_parser("doctor", help="Check the key, list models and mint a test session token")
    models = subs.add_parser("models", help="List the Gemini Live models your key can use")
    models.add_argument("--all", action="store_true", help="Include transcription/translation models")
    models.add_argument("--json", action="store_true")
    events = subs.add_parser("events", help="Show what the voice did on real calls")
    events.add_argument("--since", default="", help="timestamp, e.g. '2026-12-05 00:40'")
    events.add_argument("--event", default="", help="only one kind: tool.start, tool.end, job.start, job.end")
    events.add_argument("--tail", type=int, default=40, help="how many of the newest to show")
    events.add_argument("--json", action="store_true")
    score = subs.add_parser("score", help="Score a real call against bench/cases.json")
    score.add_argument("--since", required=True, help="timestamp the call started, e.g. '2026-12-05 00:40'")
    score.add_argument("--script", dest="script_ids", default="", help="comma-separated case ids, in order")
    parser.set_defaults(func=_dispatch)


def register(ctx) -> None:
    ctx.register_cli_command(name="hark", help="hark voice: setup checks, models, call events",
                             setup_fn=_setup, handler_fn=_dispatch)
