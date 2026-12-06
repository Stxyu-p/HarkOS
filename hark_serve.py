#!/usr/bin/env python3
"""Lightweight Standalone Server for hark (FastAPI + uvicorn, no Hermes Desktop required).

    python hark_serve.py                 # starts on http://127.0.0.1:7865
    python hark_serve.py --port 8765     # custom port
    python hark_serve.py --open          # open the voice console in your default browser
    python hark_serve.py --app           # open frameless Edge/Chrome Desktop App window

Runs in Standalone mode by default (``~/.hark/config.json`` + 10-key pool from
``~/.config/gemini-api/keys.json``), exposing the exact same ``/api/plugins/hark/*`` REST + SSE
API used by Hermes Desktop and serving the Standalone Web App from ``src/standalone/``.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import Callable, Optional
import webbrowser

ROOT = Path(__file__).resolve().parent
DEVDEPS = ROOT / ".devdeps"
if DEVDEPS.is_dir() and str(DEVDEPS) not in sys.path:
    sys.path.insert(0, str(DEVDEPS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse


def _load_hotkey_mod():
    path = ROOT / "hark_hotkey.py"
    spec = importlib.util.spec_from_file_location("hark_hotkey", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_HOTKEY_MOD = _load_hotkey_mod()
COMMAND_BUS = _HOTKEY_MOD.CommandBus()


def _load_plugin_api():
    path = ROOT / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("hark_standalone_api", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _engine_source() -> str:
    parts = sorted((ROOT / "src" / "engine").glob("*.js"))
    return "".join(p.read_text(encoding="utf-8") for p in parts)


def _style_source() -> str:
    return (ROOT / "src" / "ui.css").read_text(encoding="utf-8")


def _standalone_asset(name: str) -> str:
    return (ROOT / "src" / "standalone" / name).read_text(encoding="utf-8")


def _resolve_standalone_js(file_path: str) -> Path:
    """Resolve a relative ES module path strictly inside ``src/standalone/js/``."""
    raw = str(file_path or "").strip()
    if not raw or "\\" in raw or raw.startswith("/") or ".." in raw.split("/"):
        raise HTTPException(status_code=404, detail="JS asset not found")
    js_root = (ROOT / "src" / "standalone" / "js").resolve()
    target = (js_root / raw).resolve()
    if target == js_root or js_root not in target.parents:
        raise HTTPException(status_code=404, detail="JS asset not found")
    if target.suffix.lower() not in (".js", ".mjs") or not target.is_file():
        raise HTTPException(status_code=404, detail="JS asset not found")
    return target


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#14161b"/>'
    '<circle cx="16" cy="16" r="10.5" fill="none" stroke="#8f97a6" stroke-width="1.6" stroke-opacity="0.45"/>'
    '<circle cx="16" cy="16" r="6.5" fill="none" stroke="#eef0f4" stroke-width="1.8" stroke-opacity="0.82"/>'
    '<circle cx="16" cy="16" r="2.8" fill="#eef0f4"/>'
    '</svg>'
)


def _find_app_browser(which_fn: Callable[[str], Optional[str]] = shutil.which) -> tuple[str, str]:
    """Locate Microsoft Edge or Google Chrome executable for frameless ``--app=`` mode."""
    for kind, names, win_paths in (
        (
            "msedge",
            ("msedge", "msedge.exe"),
            (
                Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            ),
        ),
        (
            "chrome",
            ("chrome", "chrome.exe", "google-chrome", "chromium"),
            (
                Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
                Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            ),
        ),
    ):
        for candidate in names:
            found = which_fn(candidate)
            if found:
                return kind, found
        if os.name == "nt" and which_fn is shutil.which:
            for p in win_paths:
                if p.is_file():
                    return kind, str(p)
    return "", ""


def launch_desktop_app(
    url: str,
    *,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    popen_fn: Callable[..., object] = subprocess.Popen,
    open_browser_fn: Callable[..., object] = webbrowser.open,
) -> str:
    """Launch a frameless Edge/Chrome Desktop App window, falling back to the default browser."""
    kind, exe = _find_app_browser(which_fn=which_fn)
    if exe:
        try:
            popen_fn(
                [exe, f"--app={url}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return kind
        except OSError:
            pass
    open_browser_fn(url, new=2)
    return "browser"


def create_app() -> FastAPI:
    """Build the standalone FastAPI application sharing dashboard/plugin_api.py."""
    os.environ.setdefault("HARK_STANDALONE", "1")
    api = _load_plugin_api()
    core = api._core()
    core.COMMAND_BUS = COMMAND_BUS

    app = FastAPI(title="hark standalone", docs_url=None, redoc_url=None)
    app.include_router(api.router, prefix="/api/plugins/hark")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return _standalone_asset("index.html")

    @app.get("/app.css")
    async def app_css() -> PlainTextResponse:
        return PlainTextResponse(_standalone_asset("app.css"), media_type="text/css; charset=utf-8")

    @app.get("/app.js")
    async def app_js() -> PlainTextResponse:
        return PlainTextResponse(_standalone_asset("app.js"), media_type="application/javascript; charset=utf-8")

    @app.get("/js/{file_path:path}")
    async def standalone_js(file_path: str) -> PlainTextResponse:
        target = _resolve_standalone_js(file_path)
        return PlainTextResponse(
            target.read_text(encoding="utf-8"),
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/engine.js")
    async def engine_js() -> PlainTextResponse:
        return PlainTextResponse(_engine_source(), media_type="application/javascript; charset=utf-8")

    @app.get("/style.css")
    async def style_css() -> PlainTextResponse:
        return PlainTextResponse(_style_source(), media_type="text/css; charset=utf-8")

    @app.get("/favicon.svg")
    async def favicon_svg() -> PlainTextResponse:
        return PlainTextResponse(_FAVICON_SVG, media_type="image/svg+xml; charset=utf-8")

    @app.get("/api/plugins/hark/commands")
    async def get_commands(since: int = 0) -> dict:
        seq, items = COMMAND_BUS.poll(since)
        return {"ok": True, "seq": seq, "commands": items}

    @app.post("/api/plugins/hark/commands")
    async def post_command(body: dict) -> dict:
        try:
            item = COMMAND_BUS.push(str((body or {}).get("action") or ""), source="api")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        core.PROGRESS_BUS.emit("command", item["action"], "api", meta=item)
        return {"ok": True, "command": item}

    return app


def _handle_hotkey_action(action: str, api_mod) -> None:
    """Push hotkey action to COMMAND_BUS + SSE and trigger DictateEngine when applicable."""
    item = COMMAND_BUS.push(action, source="hotkey")
    core = api_mod._core()
    core.PROGRESS_BUS.emit("command", action, "hotkey", meta=item)
    if action in ("toggle_dictate", "toggle_translate"):
        mode = "translate_en" if action == "toggle_translate" else "smart"
        threading.Thread(
            target=api_mod._toggle_dictate_sync,
            args=(core, mode, True),
            name=f"hark-{action}",
            daemon=True,
        ).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run hark as a lightweight standalone voice server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("HARK_PORT", "7865")), help="Port (default 7865)")
    parser.add_argument("--open", action="store_true", help="Open the voice console in your default browser")
    parser.add_argument("--app", action="store_true", help="Launch in frameless Edge/Chrome Desktop App window")
    parser.add_argument("--hotkey", default="alt+shift+h", help="Global call toggle hotkey (default alt+shift+h)")
    parser.add_argument("--mute-hotkey", default="alt+shift+m", help="Global mute toggle hotkey (default alt+shift+m)")
    parser.add_argument("--dictate-hotkey", default="alt+shift+d", help="Global Dictate toggle hotkey (default alt+shift+d)")
    parser.add_argument("--translate-hotkey", default="alt+shift+t", help="Global Translate EN dictate hotkey (default alt+shift+t)")
    parser.add_argument("--no-hotkey", action="store_true", help="Disable Windows global hotkeys")
    args = parser.parse_args(argv)

    os.environ.setdefault("HARK_STANDALONE", "1")
    url = f"http://{args.host}:{args.port}"
    api_mod = _load_plugin_api()
    app = create_app()

    listener = None
    if not args.no_hotkey and os.name == "nt":
        listener = _HOTKEY_MOD.GlobalHotkeyListener(
            {
                "toggle_call": args.hotkey,
                "toggle_mute": args.mute_hotkey,
                "toggle_dictate": args.dictate_hotkey,
                "toggle_translate": args.translate_hotkey,
            },
            lambda act: _handle_hotkey_action(act, api_mod),
        )
        bound = listener.start()
        if bound:
            desc = ", ".join(f"{k}={v}" for k, v in bound.items())
            print(f"hark global hotkeys active: {desc}")
    print(f"hark standalone listening on {url} (Ctrl+C to stop)")
    if args.app:
        launched = launch_desktop_app(url)
        print(f"hark desktop app window launched via {launched}")
    elif args.open:
        webbrowser.open(url, new=2)
    try:
        import uvicorn
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        if listener is not None:
            listener.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
