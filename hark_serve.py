#!/usr/bin/env python3
"""Lightweight Standalone Server for hark (no Hermes Desktop required).

    python hark_serve.py                 # starts on http://127.0.0.1:7865
    python hark_serve.py --port 8765     # custom port
    python hark_serve.py --open          # open the voice console in your browser

Runs in Standalone mode by default (``~/.hark/config.json`` + 10-key pool from
``~/.config/gemini-api/keys.json``), exposing the exact same ``/api/plugins/hark/*`` REST
API used by Hermes Desktop and the web dashboard.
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


_INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>hark · Standalone Voice Secretary</title>
<style>
  :root { color-scheme: dark; --bg:#0d1016; --panel:#151a23; --border:#252c3b; --fg:#e8edf5; --muted:#8f9ab0; --accent:#5ec2ff; --danger:#ff6b6b; --ok:#4ade80; }
  * { box-sizing: border-box; }
  body { margin:0; font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif; background:var(--bg); color:var(--fg); display:flex; flex-direction:column; min-height:100vh; }
  header { display:flex; align-items:center; justify-content:space-between; padding:12px 20px; border-bottom:1px solid var(--border); background:var(--panel); }
  header h1 { margin:0; font-size:15px; font-weight:600; letter-spacing:.02em; }
  .pill { font-size:12px; color:var(--muted); padding:3px 10px; border:1px solid var(--border); border-radius:999px; }
  main { flex:1; display:grid; grid-template-columns: 320px 1fr; gap:16px; padding:16px; max-width:1180px; width:100%; margin:0 auto; }
  @media (max-width:800px) { main { grid-template-columns: 1fr; } }
  .card { background:var(--panel); border:1px solid var(--border); border-radius:14px; padding:16px; display:flex; flex-direction:column; gap:12px; }
  .orb-wrap { display:flex; flex-direction:column; align-items:center; gap:10px; padding:10px 0; }
  canvas { width:180px; height:180px; }
  .controls { display:flex; gap:8px; justify-content:center; flex-wrap:wrap; }
  button { background:#1f2736; color:var(--fg); border:1px solid var(--border); border-radius:10px; padding:8px 14px; cursor:pointer; font-weight:500; }
  button.primary { background:var(--accent); color:#081018; border-color:transparent; }
  button.danger { background:var(--danger); color:#180808; border-color:transparent; }
  button:disabled { opacity:.45; cursor:not-allowed; }
  .phase { font-size:13px; color:var(--muted); min-height:20px; }
  .feed { flex:1; overflow:auto; max-height:62vh; display:flex; flex-direction:column; gap:8px; }
  .msg { padding:8px 11px; border-radius:10px; background:#10141c; border:1px solid var(--border); white-space:pre-wrap; }
  .msg.user { border-left:3px solid var(--accent); }
  .msg.assistant { border-left:3px solid var(--ok); }
  .msg.system { border-left:3px solid var(--muted); color:var(--muted); font-size:12px; }
  .activity { font-size:12px; color:var(--muted); display:flex; flex-direction:column; gap:4px; max-height:180px; overflow:auto; }
  .edit-box { border:1px solid var(--accent); border-radius:10px; padding:10px; background:#0e1724; font-size:12px; }
  .edit-box pre { margin:6px 0; overflow:auto; max-height:120px; background:#090d14; padding:6px; border-radius:6px; }
</style>
</head>
<body>
<header>
  <h1>hark · Standalone Voice Secretary</h1>
  <span id="meta" class="pill">connecting…</span>
</header>
<main>
  <section class="card">
    <div class="orb-wrap">
      <canvas id="orb" width="360" height="360"></canvas>
      <div id="phase" class="phase">Idle</div>
      <div class="controls">
        <button id="btnCall" class="primary">Start Call</button>
        <button id="btnMute" disabled>Mute</button>
      </div>
    </div>
    <div id="editBox" class="edit-box" style="display:none"></div>
    <div>
      <div style="font-size:12px;color:var(--muted);margin-bottom:6px">Activity</div>
      <div id="activity" class="activity"></div>
    </div>
  </section>
  <section class="card">
    <div style="font-size:12px;color:var(--muted)">Transcript</div>
    <div id="feed" class="feed"></div>
  </section>
</main>
<script src="/engine.js"></script>
<script>
(function () {
  const API = '/api/plugins/hark'
  async function rest(path, opts) {
    const init = opts && opts.method ? { method: opts.method } : {}
    if (opts && opts.body !== undefined) {
      init.body = JSON.stringify(opts.body)
      init.headers = { 'Content-Type': 'application/json' }
    }
    const r = await fetch(API + path, init)
    const data = await r.json().catch(() => ({}))
    if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status))
    return data
  }

  const engine = createGeminiLiveEngine({
    rest,
    rpc: async () => { throw new Error('Hermes gateway is offline (standalone mode)') }
  })

  const btnCall = document.getElementById('btnCall')
  const btnMute = document.getElementById('btnMute')
  const phaseEl = document.getElementById('phase')
  const feedEl = document.getElementById('feed')
  const actEl = document.getElementById('activity')
  const metaEl = document.getElementById('meta')
  const editBox = document.getElementById('editBox')
  const canvas = document.getElementById('orb')
  const orb = harkCreateOrb()
  let snap = engine.snapshot()

  function render() {
    const live = snap.phase === 'live' || snap.phase === 'connecting' || snap.phase === 'reconnecting'
    btnCall.textContent = live ? 'End Call' : 'Start Call'
    btnCall.className = live ? 'danger' : 'primary'
    btnMute.disabled = !live
    btnMute.textContent = snap.muted ? 'Unmute' : 'Mute'
    phaseEl.textContent = harkPhaseLabel(snap)

    feedEl.innerHTML = ''
    for (const row of (snap.transcript || []).slice(-60)) {
      const div = document.createElement('div')
      div.className = 'msg ' + (row.role || 'system')
      div.textContent = (row.role === 'user' ? 'You: ' : row.role === 'assistant' ? (snap.agentName + ': ') : '') + (row.text || '')
      feedEl.appendChild(div)
    }
    feedEl.scrollTop = feedEl.scrollHeight

    actEl.innerHTML = ''
    for (const item of (snap.activity || []).slice(-12).reverse()) {
      const div = document.createElement('div')
      div.textContent = `${item.status === 'error' ? '✗' : item.status === 'running' ? '…' : '✓'} ${item.label}${item.detail ? ' — ' + item.detail : ''}`
      actEl.appendChild(div)
    }

    if (snap.editApproval) {
      const e = snap.editApproval
      editBox.style.display = 'block'
      editBox.innerHTML = `<div><b>Approve edit:</b> ${e.path} (line ${e.line})</div><pre>${(e.before || '')} → ${(e.after || '')}</pre><div class="controls"><button id="edYes" class="primary">Approve</button><button id="edNo" class="danger">Deny</button></div>`
      document.getElementById('edYes').onclick = () => engine.answerEdit(true)
      document.getElementById('edNo').onclick = () => engine.answerEdit(false)
    } else {
      editBox.style.display = 'none'
    }
  }

  engine.subscribe(next => { snap = next; render() })
  btnCall.onclick = () => {
    const live = snap.phase === 'live' || snap.phase === 'connecting' || snap.phase === 'reconnecting'
    if (live) engine.stop()
    else engine.start()
  }
  btnMute.onclick = () => engine.setMuted(!snap.muted)

  function tick() {
    const g = canvas.getContext('2d')
    orb.draw(g, canvas.width, snap)
    requestAnimationFrame(tick)
  }
  requestAnimationFrame(tick)

  rest('/status').then(s => {
    const keys = (s.pool && s.pool.keys) || 0
    metaEl.textContent = `${s.host_mode || 'standalone'} · ${s.model} · ${keys} keys · Alt+Shift+H`
  }).catch(() => { metaEl.textContent = 'offline' })

  // Poll global hotkey / remote command bus so Alt+Shift+H and Alt+Shift+M work from any window.
  let cmdSeq = 0
  function handleCommand(action) {
    const live = snap.phase === 'live' || snap.phase === 'connecting' || snap.phase === 'reconnecting'
    if (action === 'toggle_call') {
      if (live) engine.stop(); else engine.start()
    } else if (action === 'start_call' && !live) {
      engine.start()
    } else if (action === 'stop_call' && live) {
      engine.stop()
    } else if (action === 'toggle_mute' && live) {
      engine.setMuted(!snap.muted)
    }
  }
  async function pollCommands() {
    try {
      const res = await rest('/commands?since=' + cmdSeq)
      if (res && typeof res.seq === 'number') cmdSeq = res.seq
      for (const item of (res && res.commands) || []) {
        handleCommand(item.action)
      }
    } catch {}
  }
  rest('/commands?since=0').then(r => { if (r && typeof r.seq === 'number') cmdSeq = r.seq }).catch(() => {})
  window.setInterval(pollCommands, 350)
  render()
})()
</script>
</body>
</html>
"""


def create_app() -> FastAPI:
    """Build the standalone FastAPI application sharing dashboard/plugin_api.py."""
    os.environ.setdefault("HARK_STANDALONE", "1")
    api = _load_plugin_api()
    app = FastAPI(title="hark standalone", docs_url=None, redoc_url=None)
    app.include_router(api.router, prefix="/api/plugins/hark")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return _INDEX_HTML

    @app.get("/engine.js")
    async def engine_js() -> PlainTextResponse:
        return PlainTextResponse(_engine_source(), media_type="application/javascript; charset=utf-8")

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
        def log_message(self, fmt: str, *args) -> None:  # keep console quiet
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
                self._send(200, _INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if method == "GET" and path == "/engine.js":
                self._send(200, _engine_source().encode("utf-8"), "application/javascript; charset=utf-8")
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
