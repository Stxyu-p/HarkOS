#!/usr/bin/env python3
"""Lightweight Standalone Server for hark (stdlib ThreadingHTTPServer; FastAPI fallback via HARK_HTTP_BACKEND=fastapi).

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
    from hark.http import HttpError

    raw = str(file_path or "").strip()
    if not raw or "\\" in raw or raw.startswith("/") or ".." in raw.split("/"):
        raise HttpError(404, "JS asset not found")
    js_root = (ROOT / "src" / "standalone" / "js").resolve()
    target = (js_root / raw).resolve()
    if target == js_root or js_root not in target.parents:
        raise HttpError(404, "JS asset not found")
    if target.suffix.lower() not in (".js", ".mjs") or not target.is_file():
        raise HttpError(404, "JS asset not found")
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


# ---------------------------------------------------------------------------
# Shared write-boundary auth (stdlib adapter + FastAPI middleware)
#
# ONE rule, one copy (Task 3): ``enforce_write_boundary`` is pure — it takes
# the request facts plus the bind configuration and returns ``None`` to allow
# or ``(status, detail)`` to reject. Both the FastAPI middleware below and
# the stdlib ``ThreadingHTTPServer`` adapter call it pre-dispatch for every
# method and path, so no dispatch route (404/405/static/SSE) can skip it.
# ---------------------------------------------------------------------------


def is_loopback_host(host: str) -> bool:
    """True when ``host`` names a loopback address (incl. IPv4-mapped IPv6)."""
    bind_host = str(host or "127.0.0.1").strip()
    try:
        address = ipaddress.ip_address(bind_host)
        mapped = getattr(address, "ipv4_mapped", None)
        return address.is_loopback or bool(mapped and mapped.is_loopback)
    except ValueError:
        return bind_host.lower() == "localhost"


def validate_bind(host: str, auth_token: Optional[str] = None) -> tuple[str, bool, str]:
    """Resolve ``(bind_host, host_loopback, bearer_token)``; reject insecure binds.

    A non-loopback bind requires a bearer token of at least 24 characters
    (``HARK_AUTH_TOKEN`` when ``auth_token`` is not given) — the exact rule
    ``create_app`` enforced inline before Task 3. Raises ``RuntimeError``.
    """
    bind_host = str(host or "127.0.0.1").strip()
    bearer_token = str(auth_token if auth_token is not None else os.environ.get("HARK_AUTH_TOKEN") or "").strip()
    host_loopback = is_loopback_host(bind_host)
    if not host_loopback and len(bearer_token) < 24:
        raise RuntimeError("non-loopback HARK binding requires HARK_AUTH_TOKEN with at least 24 characters.")
    return bind_host, host_loopback, bearer_token


def _header_get(headers: Any, name: str, default: str = "") -> str:
    """Case-insensitive header read over dicts and our ``Headers`` alike.

    Iterates items rather than trusting ``.get(name)``: plain dicts are
    case-sensitive, and ``Authorization`` must match ``authorization``.
    """
    if headers is None:
        return default
    items = getattr(headers, "items", None)
    if callable(items):
        wanted = name.lower()
        for key, value in items():
            if str(key).lower() == wanted:
                return "" if value is None else str(value)
        return default
    getter = getattr(headers, "get", None)
    if callable(getter):
        value = getter(name, default)
        return "" if value is None else str(value)
    return default


def enforce_write_boundary(
    method: str,
    client_host: str,
    headers: Any,
    cookies: Any,
    *,
    host_loopback: bool,
    bearer_token: str,
    verify_fn: Callable[[Optional[str], Optional[str]], bool],
) -> Optional[tuple[int, str]]:
    """The single loopback/bearer/origin/UI-session rule.

    Returns ``None`` when the request may proceed, else ``(status, detail)``
    with the byte-identical legacy detail strings. Semantics are exactly the
    pre-Task-3 ``enforce_standalone_write_boundary`` middleware body:

    - non-loopback client + loopback-bound server -> 403 device-only
      (every method, reads included);
    - non-loopback client + remote-bound server -> OPTIONS passes, anything
      else needs ``Authorization: Bearer <token>`` (constant-time compare),
      else 401;
    - loopback client: GET/HEAD/OPTIONS pass; writes need a loopback
      ``Origin`` (when present) and a verified UI session
      (``hark_ui_session`` cookie + ``X-Hark-UI-Token`` header).
    """
    verb = str(method or "").upper()
    try:
        client_address = ipaddress.ip_address(str(client_host or ""))
        mapped_client = getattr(client_address, "ipv4_mapped", None)
        client_loopback = client_address.is_loopback or bool(mapped_client and mapped_client.is_loopback)
    except ValueError:
        client_loopback = False
    if not client_loopback:
        if host_loopback:
            return 403, "This HARK server accepts requests from this device only."
        if verb == "OPTIONS":
            return None
        supplied = _header_get(headers, "authorization")
        expected = f"Bearer {bearer_token}"
        if not hmac.compare_digest(supplied, expected):
            return 401, "A valid bearer token is required for remote access."
        return None
    if verb in {"GET", "HEAD", "OPTIONS"}:
        return None
    origin = _header_get(headers, "origin")
    if origin:
        from urllib.parse import urlsplit

        origin_host = (urlsplit(origin).hostname or "").lower()
        if origin_host not in {"localhost", "127.0.0.1", "::1"}:
            return 403, "Cross-origin writes are forbidden."
    cookie_map = cookies or {}
    session_id = cookie_map.get("hark_ui_session") if hasattr(cookie_map, "get") else None
    ui_token = _header_get(headers, "X-Hark-UI-Token", None)  # type: ignore[arg-type]
    if not verify_fn(session_id, ui_token):
        return 403, "A verified HARK UI session is required."
    return None


def create_app(
    api_mod: Any = None, *, host: str = "127.0.0.1", auth_token: Optional[str] = None
) -> "FastAPI":
    """Build the standalone app with a loopback-only UI trust boundary by default."""
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

    # ``from __future__ import annotations`` makes every annotation a string;
    # FastAPI resolves nested-handler annotations against module globals, so
    # publish ONLY the annotation-referenced names there (Request/HTMLResponse/
    # PlainTextResponse). FastAPI/JSONResponse/HTTPException are runtime
    # closure references and stay local. No module-level fastapi import.
    globals().update({
        "Request": Request,
        "HTMLResponse": HTMLResponse, "PlainTextResponse": PlainTextResponse,
    })

    os.environ.setdefault("HARK_STANDALONE", "1")
    api = api_mod if api_mod is not None else _load_plugin_api()
    core = api._core()
    core.COMMAND_BUS = COMMAND_BUS

    # Shared bind/token validation (also used by the stdlib adapter path).
    bind_host, host_loopback, bearer_token = validate_bind(host, auth_token)

    app = FastAPI(title="hark standalone", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def enforce_standalone_write_boundary(request, call_next):
        # Delegates to the single shared rule (stdlib adapter uses it too).
        rejection = enforce_write_boundary(
            request.method,
            request.client.host if request.client else "",
            request.headers,
            request.cookies,
            host_loopback=host_loopback,
            bearer_token=bearer_token,
            verify_fn=core.UI_SESSIONS.verify,
        )
        if rejection is not None:
            status, detail = rejection
            return JSONResponse({"detail": detail}, status_code=status)
        return await call_next(request)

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
        from hark.http import HttpError

        try:
            target = _resolve_standalone_js(file_path)
        except HttpError as exc:
            # Migration glue (mirror of the stdlib twin): the shared guard
            # raises HttpError; FastAPI renders HTTPException identically.
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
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

    # Mounted AFTER create_app's own routes (first-match wins): the
    # /commands routes above take precedence over the catch-all, and the
    # catch-all answers 404/405 for everything else under the prefix.
    from hark_fastapi_compat import mount_on_fastapi

    mount_on_fastapi(app, api.router, prefix="/api/plugins/hark")

    return app


# ---------------------------------------------------------------------------
# Stdlib static routes + handler wiring (Task 3)
#
# ``create_static_router`` mirrors the FastAPI handlers in ``create_app``
# above handler-for-handler (same asset helpers, same cookie semantics,
# same commands logic) on the zero-dependency ``hark.http.Router``.
# ``make_stdlib_handler`` validates the bind with the shared rule and
# returns a ``BaseHTTPRequestHandler`` subclass for ``ThreadingHTTPServer``.
# ``main()`` defaults to the stdlib backend; HARK_HTTP_BACKEND=fastapi
# keeps the FastAPI/uvicorn path as an opt-in fallback (Task 7 flip).
# ---------------------------------------------------------------------------


def _stdlib_static_response(request: Any, text: str, media_type: str):
    """ETag/no-cache static response, mirroring ``_static_response``."""
    import hashlib

    from hark.http import Response

    etag = '"' + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] + '"'
    inm = _header_get(getattr(request, "headers", None), "if-none-match")
    if inm.strip() == etag:
        return Response(
            "", status=304, media_type=media_type,
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )
    return Response(
        text, status=200, media_type=media_type,
        headers={"Cache-Control": "no-cache", "ETag": etag},
    )


def create_static_router(core: Any, *, commands: Any = None):
    """Build the standalone static/commands Router (stdlib twin of create_app's)."""
    from hark.http import HttpError, Response, Router

    bus = commands if commands is not None else COMMAND_BUS
    router = Router()

    @router.get("/")
    async def index(request):
        session_id, ui_token, _ = core.UI_SESSIONS.ensure_session(request.cookies.get("hark_ui_session"))
        html = _standalone_asset("index.html")
        html = html.replace("</head>", f'<meta name="hark-ui-token" content="{ui_token}"></head>', 1)
        response = Response(html, status=200, media_type="text/html; charset=utf-8")
        secure = "; Secure" if getattr(getattr(request, "url", None), "scheme", "http") == "https" else ""
        response.headers.append(
            "Set-Cookie",
            f"hark_ui_session={session_id}; HttpOnly; Path=/; Max-Age={60 * 60 * 24 * 30}; SameSite=strict{secure}",
        )
        response.headers.set("Cache-Control", "no-store, no-cache, must-revalidate, private")
        response.headers.set("Pragma", "no-cache")
        return response

    @router.get("/overlay")
    async def overlay_page(request):
        try:
            text = _standalone_asset("overlay.html")
        except FileNotFoundError:
            raise HttpError(status_code=404, detail="Overlay page not found") from None
        return _stdlib_static_response(request, text, "text/html; charset=utf-8")

    @router.get("/app.css")
    async def app_css(request):
        return _stdlib_static_response(
            request, _cached_asset("app.css", [ROOT / "src" / "standalone" / "app.css"]), "text/css; charset=utf-8"
        )

    @router.get("/app.js")
    async def app_js(request):
        return _stdlib_static_response(
            request, _cached_asset("app.js", [ROOT / "src" / "standalone" / "app.js"]), "application/javascript; charset=utf-8"
        )

    @router.get("/js/{file_path:path}")
    async def standalone_js(file_path: str, request):
        # _resolve_standalone_js raises hark.http.HttpError (Task 7);
        # Router.dispatch renders it as {"detail": ...} -- no translation.
        target = _resolve_standalone_js(file_path)
        return _stdlib_static_response(
            request, _cached_asset(f"js:{file_path}", [target]), "application/javascript; charset=utf-8"
        )

    @router.get("/engine.js")
    async def engine_js(request):
        parts = sorted((ROOT / "src" / "engine").glob("*.js"))
        return _stdlib_static_response(
            request, _cached_asset("engine", parts), "application/javascript; charset=utf-8"
        )

    @router.get("/style.css")
    async def style_css(request):
        return _stdlib_static_response(
            request, _cached_asset("style.css", [ROOT / "src" / "ui.css"]), "text/css; charset=utf-8"
        )

    @router.get("/favicon.svg")
    async def favicon_svg(request):
        return _stdlib_static_response(request, _FAVICON_SVG, "image/svg+xml; charset=utf-8")

    @router.get("/api/plugins/hark/commands")
    async def get_commands(since: int = 0) -> dict:
        seq, items = bus.poll(since)
        return {"ok": True, "seq": seq, "commands": items}

    @router.post("/api/plugins/hark/commands")
    async def post_command(body: dict) -> dict:
        try:
            item = bus.push(str((body or {}).get("action") or ""), source="api")
        except ValueError as exc:
            raise HttpError(status_code=400, detail=str(exc)) from None
        core.PROGRESS_BUS.emit("command", item["action"], "api", meta=item)
        return {"ok": True, "command": item}

    return router


def make_stdlib_handler(routers: Any, *, host: str = "127.0.0.1", auth_token: Optional[str] = None, core: Any):
    """Validate the bind (shared rule) and build the stdlib handler class.

    The shared gate is injected — ``hark.http.server`` never imports this
    module (zero-dependency rule); the adapter calls it pre-dispatch for
    every method and path, so there is exactly one copy of the auth rule.
    """
    from hark.http.server import make_handler

    bind_host, host_loopback, bearer_token = validate_bind(host, auth_token)
    return make_handler(
        list(routers), host=bind_host, auth_token=bearer_token, core=core,
        enforce_fn=enforce_write_boundary, host_loopback=host_loopback,
    )


def serve_stdlib(routers: Any, *, host: str = "127.0.0.1", port: int = 7865, auth_token: Optional[str] = None, core: Any) -> None:
    """Serve ``routers`` via ThreadingHTTPServer until Ctrl+C / shutdown()."""
    from functools import partial

    from hark.http.server import serve

    factory = partial(make_stdlib_handler, routers, host=host, auth_token=auth_token, core=core)
    serve(host, port, factory)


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

    # Backend selection (Task 7 flip): stdlib is the default;
    # HARK_HTTP_BACKEND=fastapi keeps the legacy uvicorn path as an opt-in
    # fallback. Unknown values fail loud (return 2) instead of silently
    # serving on a backend the operator did not ask for.
    backend = os.environ.get("HARK_HTTP_BACKEND", "stdlib").strip().lower()
    if backend not in ("stdlib", "fastapi"):
        print(
            f"error: unknown HARK_HTTP_BACKEND={backend!r} "
            "(expected 'stdlib' (default) or 'fastapi')",
            file=sys.stderr,
        )
        return 2

    os.environ.setdefault("HARK_STANDALONE", "1")
    url = f"http://{args.host}:{args.port}"
    api_mod = _load_plugin_api()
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
            if getattr(listener, "failed", None):
                conflicts = ", ".join(f"{k}={v}" for k, v in listener.failed.items())
                print(f"hark global hotkey conflicts: {conflicts}", file=sys.stderr)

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
        if backend == "fastapi":
            # Legacy fallback, byte-unchanged: create_app + uvicorn.
            app = create_app(api_mod=api_mod, host=args.host, auth_token=os.environ.get("HARK_AUTH_TOKEN"))
            import uvicorn
            uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
        else:
            # Default (stdlib): static router first (its /commands routes
            # win), then the api router under /api/plugins/hark -- same
            # composition serve_app uses in tests, via serve_stdlib.
            from hark.http import Router

            core.COMMAND_BUS = COMMAND_BUS
            api_router = Router(prefix="/api/plugins/hark")
            api_router.include_router(api_mod.router)
            serve_stdlib(
                [create_static_router(core), api_router],
                host=args.host, port=args.port,
                auth_token=os.environ.get("HARK_AUTH_TOKEN"), core=core,
            )
    finally:
        overlay_mod = sys.modules.get("hark.overlay")
        ctrl = getattr(overlay_mod, "OVERLAY", None) if overlay_mod is not None else None
        if overlay_started or (ctrl is not None and ctrl.is_running()):
            api_mod._toggle_overlay_sync(core, False)
        if listener is not None:
            listener.stop()
        mcp_mod = sys.modules.get("hark_mcp")
        if mcp_mod is not None and callable(getattr(mcp_mod, "shutdown_mcp_servers", None)):
            try:
                mcp_mod.shutdown_mcp_servers()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
