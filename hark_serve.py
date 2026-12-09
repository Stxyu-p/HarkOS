#!/usr/bin/env python3
"""Lightweight Standalone Server for hark (FastAPI + uvicorn).

    python hark_serve.py                 # starts on http://127.0.0.1:7865
    python hark_serve.py --port 8765     # custom port
    python hark_serve.py --open          # open the voice console in your default browser
    python hark_serve.py --app           # open frameless Edge/Chrome Desktop App window

Runs in Standalone mode by default using the OS-native HARK user-data directory and its
10-key pool (see ``docs/USER_DATA_PATHS.md``), exposing the same ``/api/plugins/hark/*`` REST + SSE
API serving the Standalone Web App from ``src/standalone/``.
"""

from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import hmac
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from typing import Any, Callable, Optional
import webbrowser

ROOT = Path(__file__).resolve().parent
DEVDEPS = ROOT / ".devdeps"
if DEVDEPS.is_dir() and str(DEVDEPS) not in sys.path:
    sys.path.insert(0, str(DEVDEPS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, JSONResponse


def _load_hotkey_mod():
    path = ROOT / "hark" / "tools" / "hotkey.py"
    spec = importlib.util.spec_from_file_location("hark_hotkey", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_HOTKEY_MOD = _load_hotkey_mod()
COMMAND_BUS = _HOTKEY_MOD.CommandBus()


def _load_plugin_api():
    path = ROOT / "hark_api.py"
    spec = importlib.util.spec_from_file_location("hark_standalone_api", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_ASSET_CACHE: dict[str, tuple[float, str]] = {}


def _cached_asset(key: str, paths: list[Path]) -> str:
    sig = 0.0
    for p in paths:
        try:
            sig = max(sig, p.stat().st_mtime)
        except OSError:
            pass
    hit = _ASSET_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return hit[1]
    text = "".join(p.read_text(encoding="utf-8") for p in paths)
    _ASSET_CACHE[key] = (sig, text)
    return text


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


def _windows_browser_candidates(*relative_parts: str) -> tuple[Path, ...]:
    """Build Edge/Chrome fallback paths from Windows install-dir env vars.

    This avoids assuming that Windows or the browsers live on drive ``C:``.
    """
    candidates: list[Path] = []
    seen: set[str] = set()
    for env_name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "LOCALAPPDATA"):
        base = os.environ.get(env_name, "").strip()
        if not base:
            continue
        candidate = Path(base).joinpath(*relative_parts)
        key = str(candidate).lower()
        if key not in seen:
            seen.add(key)
            candidates.append(candidate)
    return tuple(candidates)


def _find_app_browser(which_fn: Callable[[str], Optional[str]] = shutil.which) -> tuple[str, str]:
    """Locate Microsoft Edge or Google Chrome executable for frameless ``--app=`` mode."""
    for kind, names, win_paths in (
        (
            "msedge",
            ("msedge", "msedge.exe"),
            _windows_browser_candidates("Microsoft", "Edge", "Application", "msedge.exe"),
        ),
        (
            "chrome",
            ("chrome", "chrome.exe", "google-chrome", "chromium"),
            _windows_browser_candidates("Google", "Chrome", "Application", "chrome.exe"),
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


def create_app(
    api_mod: Any = None, *, host: str = "127.0.0.1", auth_token: Optional[str] = None
) -> FastAPI:
    """Build the standalone app with a loopback-only UI trust boundary by default."""
    os.environ.setdefault("HARK_STANDALONE", "1")
    api = api_mod if api_mod is not None else _load_plugin_api()
    core = api._core()
    core.COMMAND_BUS = COMMAND_BUS

    bind_host = str(host or "127.0.0.1").strip()
    bearer_token = str(auth_token if auth_token is not None else os.environ.get("HARK_AUTH_TOKEN") or "").strip()
    try:
        bind_address = ipaddress.ip_address(bind_host)
        mapped_bind = getattr(bind_address, "ipv4_mapped", None)
        host_loopback = bind_address.is_loopback or bool(mapped_bind and mapped_bind.is_loopback)
    except ValueError:
        host_loopback = bind_host.lower() == "localhost"
    if not host_loopback and len(bearer_token) < 24:
        raise RuntimeError("non-loopback HARK binding requires HARK_AUTH_TOKEN with at least 24 characters.")

    app = FastAPI(title="hark standalone", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def enforce_standalone_write_boundary(request, call_next):
        method = request.method.upper()
        client_host = request.client.host if request.client else ""
        try:
            client_address = ipaddress.ip_address(client_host)
            mapped_client = getattr(client_address, "ipv4_mapped", None)
            client_loopback = client_address.is_loopback or bool(mapped_client and mapped_client.is_loopback)
        except ValueError:
            client_loopback = False
        if not client_loopback:
            if host_loopback:
                return JSONResponse({"detail": "This HARK server accepts requests from this device only."}, status_code=403)
            if method == "OPTIONS":
                return await call_next(request)
            supplied = request.headers.get("authorization", "")
            expected = f"Bearer {bearer_token}"
            if not hmac.compare_digest(supplied, expected):
                return JSONResponse({"detail": "A valid bearer token is required for remote access."}, status_code=401)
            return await call_next(request)
        if method in {"GET", "HEAD", "OPTIONS"}:
            return await call_next(request)
        origin = request.headers.get("origin", "")
        if origin:
            from urllib.parse import urlsplit
            origin_host = (urlsplit(origin).hostname or "").lower()
            if origin_host not in {"localhost", "127.0.0.1", "::1"}:
                return JSONResponse({"detail": "Cross-origin writes are forbidden."}, status_code=403)
        session_id = request.cookies.get("hark_ui_session")
        ui_token = request.headers.get("X-Hark-UI-Token")
        if not core.UI_SESSIONS.verify(session_id, ui_token):
            return JSONResponse({"detail": "A verified HARK UI session is required."}, status_code=403)
        return await call_next(request)

    app.include_router(api.router, prefix="/api/plugins/hark")

    from fastapi.middleware.gzip import GZipMiddleware

    app.add_middleware(GZipMiddleware, minimum_size=1024)

    def _static_response(text: str, media_type: str, request=None) -> PlainTextResponse:
        import hashlib

        etag = '"' + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] + '"'
        inm = request.headers.get("if-none-match", "") if request is not None else ""
        if inm.strip() == etag:
            resp = PlainTextResponse("", status_code=304)
            resp.headers["ETag"] = etag
            resp.headers["Cache-Control"] = "no-cache"
            return resp
        resp = PlainTextResponse(text, media_type=media_type)
        # Revalidate every load: dev edits must show without a manual cache purge,
        # while unchanged files still answer 304 via ETag.
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["ETag"] = etag
        return resp

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        session_id, ui_token, _ = core.UI_SESSIONS.ensure_session(request.cookies.get("hark_ui_session"))
        html = _standalone_asset("index.html")
        html = html.replace("</head>", f'<meta name="hark-ui-token" content="{ui_token}"></head>', 1)
        response = HTMLResponse(html)
        response.set_cookie(
            "hark_ui_session", session_id, httponly=True, secure=request.url.scheme == "https",
            samesite="strict", path="/", max_age=60 * 60 * 24 * 30,
        )
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["Pragma"] = "no-cache"
        return response

    @app.get("/overlay", response_class=HTMLResponse)
    async def overlay_page(request: Request) -> PlainTextResponse:
        try:
            text = _standalone_asset("overlay.html")
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Overlay page not found") from None
        return _static_response(text, "text/html; charset=utf-8", request)

    @app.get("/app.css")
    async def app_css(request: Request) -> PlainTextResponse:
        return _static_response(_cached_asset("app.css", [ROOT / "src" / "standalone" / "app.css"]), "text/css; charset=utf-8", request)

    @app.get("/app.js")
    async def app_js(request: Request) -> PlainTextResponse:
        return _static_response(_cached_asset("app.js", [ROOT / "src" / "standalone" / "app.js"]), "application/javascript; charset=utf-8", request)

    @app.get("/js/{file_path:path}")
    async def standalone_js(file_path: str, request: Request) -> PlainTextResponse:
        target = _resolve_standalone_js(file_path)
        return _static_response(_cached_asset(f"js:{file_path}", [target]), "application/javascript; charset=utf-8", request)

    @app.get("/engine.js")
    async def engine_js(request: Request) -> PlainTextResponse:
        parts = sorted((ROOT / "src" / "engine").glob("*.js"))
        return _static_response(_cached_asset("engine", parts), "application/javascript; charset=utf-8", request)

    @app.get("/style.css")
    async def style_css(request: Request) -> PlainTextResponse:
        return _static_response(_cached_asset("style.css", [ROOT / "src" / "ui.css"]), "text/css; charset=utf-8", request)

    @app.get("/favicon.svg")
    async def favicon_svg(request: Request) -> PlainTextResponse:
        return _static_response(_FAVICON_SVG, "image/svg+xml; charset=utf-8", request)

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


def _hotkey_bindings_from_settings(
    settings: dict[str, Any],
    overrides: Optional[dict[str, Optional[str]]] = None,
) -> dict[str, str]:
    """Build the 6 global hotkey bindings from saved settings with optional CLI overrides."""
    mapping = {
        "toggle_call": str(settings.get("hotkey_call") or "alt+shift+h").strip(),
        "toggle_mute": str(settings.get("hotkey_mute") or "alt+shift+m").strip(),
        "toggle_dictate": str(settings.get("hotkey_dictate") or "alt+shift+d").strip(),
        "toggle_translate": str(settings.get("hotkey_translate") or "alt+shift+t").strip(),
        "toggle_orb": str(settings.get("hotkey_orb") or "alt+shift+o").strip(),
        "point_ask": str(settings.get("hotkey_point_ask") or "alt+shift+a").strip(),
    }
    if overrides:
        for cmd, val in overrides.items():
            if cmd in mapping and val is not None:
                mapping[cmd] = str(val).strip()
    return mapping


def attach_hotkey_listener(api_mod: Any, listener: Any) -> None:
    """Wire live rebind & status hooks between ``GlobalHotkeyListener`` and ``dashboard/plugin_api.py``."""
    def _rebind(enabled: bool, new_bindings: dict[str, str]) -> dict[str, Any]:
        if not enabled:
            listener.stop()
            listener.registered = {}
            listener.failed = {}
            return {"registered": {}, "failed": {}}
        return listener.rebind(new_bindings)

    def _status() -> dict[str, Any]:
        return listener.status()

    api_mod.register_hotkey_hooks(rebind_fn=_rebind, status_fn=_status)


def _handle_hotkey_action(action: str, api_mod: Any) -> None:
    """Push hotkey action to COMMAND_BUS + SSE and trigger Dictate/Orb/Point-Ask when applicable."""
    item = COMMAND_BUS.push(action, source="hotkey")
    core = api_mod._core()
    core.PROGRESS_BUS.emit("command", action, "hotkey", meta=item)
    if action in ("toggle_dictate", "toggle_translate"):
        mode = "translate_en" if action == "toggle_translate" else None
        threading.Thread(
            target=api_mod._toggle_dictate_sync,
            args=(core, mode, True),
            name=f"hark-{action}",
            daemon=True,
        ).start()
    elif action == "toggle_orb":
        threading.Thread(
            target=api_mod._toggle_overlay_sync,
            args=(core, None),
            name="hark-toggle-orb",
            daemon=True,
        ).start()
    elif action == "point_ask":
        overlay_mod = sys.modules.get("hark.overlay")
        ctrl = getattr(overlay_mod, "OVERLAY", None) if overlay_mod is not None else None
        if ctrl is not None and ctrl.is_running():
            try:
                ctrl.snap_near_cursor()
            except Exception:
                pass
        threading.Thread(
            target=api_mod._point_ask_sync,
            args=(core, {}),
            name="hark-point-ask",
            daemon=True,
        ).start()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run hark as a lightweight standalone voice server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("HARK_PORT", "7865")), help="Port (default 7865)")
    parser.add_argument("--open", action="store_true", help="Open the voice console in your default browser")
    parser.add_argument("--app", action="store_true", help="Launch in frameless Edge/Chrome Desktop App window")
    parser.add_argument("--overlay", action="store_true", help="Launch Floating Desktop Orb overlay on startup (default off)")
    parser.add_argument("--dictate-only", action="store_true", help="Open directly in isolated Dictate (STT-only) mode")
    parser.add_argument("--hotkey", default=None, help="Override global call toggle hotkey (default from settings)")
    parser.add_argument("--mute-hotkey", default=None, help="Override global mute toggle hotkey (default from settings)")
    parser.add_argument("--dictate-hotkey", default=None, help="Override global Dictate toggle hotkey (default from settings)")
    parser.add_argument("--translate-hotkey", default=None, help="Override global Translate EN dictate hotkey (default from settings)")
    parser.add_argument("--orb-hotkey", default=None, help="Override Floating Desktop Orb toggle hotkey (default from settings)")
    parser.add_argument("--point-ask-hotkey", default=None, help="Override Point & Ask cursor crop hotkey (default from settings)")
    parser.add_argument("--no-hotkey", action="store_true", help="Disable Windows global hotkeys")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)

    os.environ.setdefault("HARK_STANDALONE", "1")
    url = f"http://{args.host}:{args.port}"
    api_mod = _load_plugin_api()
    app = create_app(api_mod=api_mod, host=args.host, auth_token=os.environ.get("HARK_AUTH_TOKEN"))
    core = api_mod._core()
    settings = core.load_settings()

    listener = None
    if not args.no_hotkey and os.name == "nt":
        bindings = _hotkey_bindings_from_settings(
            settings,
            overrides={
                "toggle_call": args.hotkey,
                "toggle_mute": args.mute_hotkey,
                "toggle_dictate": args.dictate_hotkey,
                "toggle_translate": args.translate_hotkey,
                "toggle_orb": args.orb_hotkey,
                "point_ask": args.point_ask_hotkey,
            },
        )
        listener = _HOTKEY_MOD.GlobalHotkeyListener(
            bindings,
            lambda act: _handle_hotkey_action(act, api_mod),
        )
        attach_hotkey_listener(api_mod, listener)
        if bool(settings.get("hotkeys_enabled", True)):
            bound = listener.start()
            if bound:
                desc = ", ".join(f"{k}={v}" for k, v in bound.items())
                print(f"hark global hotkeys active: {desc}")

    overlay_started = False
    if args.overlay:
        res = api_mod._toggle_overlay_sync(core, True)
        overlay_started = bool(res.get("running"))
        if overlay_started:
            print("hark floating desktop orb overlay active")

    launch_url = f"{url}/?mode=dictate" if args.dictate_only else url
    print(f"HarkOS standalone listening on {launch_url} (Ctrl+C to stop)")
    if args.app:
        launched = launch_desktop_app(launch_url)
        print(f"hark desktop app window launched via {launched}")
    elif args.open:
        webbrowser.open(launch_url, new=2)
    try:
        import uvicorn
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        if overlay_started:
            api_mod._toggle_overlay_sync(core, False)
        if listener is not None:
            listener.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
