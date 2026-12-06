#!/usr/bin/env python3
"""Lightweight Standalone Server for hark (no Hermes Desktop required).

    python hark_serve.py                 # starts on http://127.0.0.1:7865
    python hark_serve.py --port 8765     # custom port
    python hark_serve.py --open          # open the voice console in your default browser

Runs in Standalone mode by default (``~/.hark/config.json`` + 10-key pool from
``~/.config/gemini-api/keys.json``), exposing the exact same ``/api/plugins/hark/*`` REST
API used by Hermes Desktop and serving the dedicated Standalone Web App from
``src/standalone/{index.html,app.css,app.js}``.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import sys
import webbrowser

ROOT = Path(__file__).resolve().parent
DEVDEPS = ROOT / ".devdeps"
if DEVDEPS.is_dir() and str(DEVDEPS) not in sys.path:
    sys.path.insert(0, str(DEVDEPS))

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


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="8" fill="#14161b"/>'
    '<circle cx="16" cy="16" r="10.5" fill="none" stroke="#8f97a6" stroke-width="1.6" stroke-opacity="0.45"/>'
    '<circle cx="16" cy="16" r="6.5" fill="none" stroke="#eef0f4" stroke-width="1.8" stroke-opacity="0.82"/>'
    '<circle cx="16" cy="16" r="2.8" fill="#eef0f4"/>'
    '</svg>'
)


def create_app() -> FastAPI:
    """Build the standalone FastAPI application sharing dashboard/plugin_api.py."""
    os.environ.setdefault("HARK_STANDALONE", "1")
    api = _load_plugin_api()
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
        return {"ok": True, "command": item}

    return app


def _run_stdlib_server(host: str, port: int) -> None:
    """Zero-dependency ThreadingHTTPServer fallback when uvicorn is not installed."""
    import asyncio
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import urllib.parse

    api = _load_plugin_api()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _read_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except ValueError:
                return {}

        def _dispatch(self, method: str) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if method == "GET" and path == "/":
                self._send(200, _standalone_asset("index.html").encode("utf-8"), "text/html; charset=utf-8")
                return
            if method == "GET" and path == "/app.css":
                self._send(200, _standalone_asset("app.css").encode("utf-8"), "text/css; charset=utf-8")
                return
            if method == "GET" and path == "/app.js":
                self._send(200, _standalone_asset("app.js").encode("utf-8"), "application/javascript; charset=utf-8")
                return
            if method == "GET" and path == "/engine.js":
                self._send(200, _engine_source().encode("utf-8"), "application/javascript; charset=utf-8")
                return
            if method == "GET" and path == "/style.css":
                self._send(200, _style_source().encode("utf-8"), "text/css; charset=utf-8")
                return
            if method == "GET" and path == "/favicon.svg":
                self._send(200, _FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8")
                return
            prefix = "/api/plugins/hark"
            if not path.startswith(prefix):
                self._json(404, {"detail": "Not found"})
                return
            sub = path[len(prefix):] or "/"
            qs = urllib.parse.parse_qs(parsed.query)
            body = self._read_body() if method == "POST" else {}
            try:
                if method == "GET" and sub == "/status":
                    out = asyncio.run(api.get_status())
                elif method == "GET" and sub == "/models":
                    out = asyncio.run(api.get_models(all=qs.get("all", [""])[0].lower() in ("1", "true")))
                elif method == "GET" and sub == "/journal":
                    out = asyncio.run(api.get_journal())
                elif method == "GET" and sub == "/look":
                    out = asyncio.run(api.get_look())
                elif method == "GET" and sub == "/memory":
                    out = asyncio.run(api.get_memory())
                elif method == "GET" and sub == "/commands":
                    since = int(qs.get("since", ["0"])[0] or 0)
                    seq, items = COMMAND_BUS.poll(since)
                    out = {"ok": True, "seq": seq, "commands": items}
                elif method == "POST" and sub == "/commands":
                    try:
                        item = COMMAND_BUS.push(str(body.get("action") or ""), source="api")
                    except ValueError as exc:
                        self._json(400, {"detail": str(exc)})
                        return
                    out = {"ok": True, "command": item}
                elif method == "POST" and sub == "/session":
                    out = asyncio.run(api.create_session(body))
                elif method == "POST" and sub == "/tool":
                    out = asyncio.run(api.run_tool(body))
                elif method == "POST" and sub == "/log":
                    out = asyncio.run(api.log_tool_call(body))
                elif method == "POST" and sub == "/journal/note":
                    out = asyncio.run(api.post_journal_note(body))
                elif method == "POST" and sub == "/edit/answer":
                    out = asyncio.run(api.post_edit_answer(body))
                elif method == "POST" and sub == "/settings":
                    out = asyncio.run(api.post_settings(body))
                elif method == "POST" and sub == "/persona":
                    out = asyncio.run(api.post_persona(body))
                elif method == "DELETE" and sub.startswith("/persona/"):
                    out = asyncio.run(api.remove_persona(sub[len("/persona/"):]))
                else:
                    self._json(404, {"detail": f"Unknown route {method} {sub}"})
                    return
                self._json(200, out)
            except Exception as exc:
                code = int(getattr(exc, "status_code", 500) or 500)
                detail = str(getattr(exc, "detail", exc))
                self._json(code, {"detail": detail})

        def do_GET(self) -> None: self._dispatch("GET")
        def do_POST(self) -> None: self._dispatch("POST")
        def do_DELETE(self) -> None: self._dispatch("DELETE")

    server = ThreadingHTTPServer((host, port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run hark as a lightweight standalone voice server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("HARK_PORT", "7865")), help="Port (default 7865)")
    parser.add_argument("--open", action="store_true", help="Open the voice console in your default browser")
    parser.add_argument("--hotkey", default="alt+shift+h", help="Global call toggle hotkey (default alt+shift+h)")
    parser.add_argument("--mute-hotkey", default="alt+shift+m", help="Global mute toggle hotkey (default alt+shift+m)")
    parser.add_argument("--no-hotkey", action="store_true", help="Disable Windows global hotkeys")
    args = parser.parse_args(argv)

    os.environ.setdefault("HARK_STANDALONE", "1")
    url = f"http://{args.host}:{args.port}"
    listener = None
    if not args.no_hotkey and os.name == "nt":
        listener = _HOTKEY_MOD.GlobalHotkeyListener(
            {"toggle_call": args.hotkey, "toggle_mute": args.mute_hotkey},
            lambda act: COMMAND_BUS.push(act, source="hotkey"),
        )
        bound = listener.start()
        if bound:
            desc = ", ".join(f"{k}={v}" for k, v in bound.items())
            print(f"hark global hotkeys active: {desc}")
    print(f"hark standalone listening on {url} (Ctrl+C to stop)")
    if args.open:
        webbrowser.open(url, new=2)
    try:
        try:
            import uvicorn
            uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
        except ImportError:
            _run_stdlib_server(args.host, args.port)
    finally:
        if listener is not None:
            listener.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
