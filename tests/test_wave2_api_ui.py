"""Wave 2 Task 6 tests: Hardened Forge REST API, Sandboxed Widget Card & Forge Workshop UI."""

from __future__ import annotations

from pathlib import Path
import subprocess

from fastapi import FastAPI
from fastapi.testclient import TestClient

import hark_api
import hark_core
from hark.forge.store import ForgeStore

ROOT = Path(__file__).resolve().parent.parent


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(hark_api.router, prefix="/api/plugins/hark")
    return TestClient(app, client=("127.0.0.1", 50000))


def test_forge_rest_endpoints_and_security_guards(tmp_path: Path, monkeypatch):
    store = ForgeStore(base_dir=tmp_path / "forge")
    monkeypatch.setattr("hark.forge.store.FORGE_STORE", store)
    client = _client()

    # GET /forge lists starter items + watcher status
    res = client.get("/api/plugins/hark/forge")
    assert res.status_code == 200
    body = res.json()
    assert body["count"] >= 10
    assert body["watcher"]["watching"] is False

    # POST /forge/run on starter widget returns rendered metadata without raw HTML
    run_res = client.post(
        "/api/plugins/hark/forge/run",
        json={"id": "diagram", "params": {"title": "Flow", "nodes": ["A", "B"]}},
        headers={"Origin": "http://127.0.0.1:8787"},
    )
    assert run_res.status_code == 200
    rdata = run_res.json()
    assert rdata["status"] == "rendered" and "html" not in rdata

    # Non-localhost origin MUST be rejected on mutating Forge endpoints (HTTP 403)
    evil = client.post(
        "/api/plugins/hark/forge/create",
        json={"id": "evil_script", "kind": "script", "spec": {"source": "def run(p): return 1"}},
        headers={"Origin": "https://evil.example"},
    )
    assert evil.status_code == 403

    # Script creation with spoofed approved=True in client JSON MUST still park at Tier 4 click-only
    spoof = client.post(
        "/api/plugins/hark/forge/create",
        json={
            "id": "safe_calc",
            "kind": "script",
            "approved": True,
            "approval_source": "ui_click",
            "spec": {"source": "def run(p): return {'x': 1}"},
            "smoke_input": {},
        },
        headers={"Origin": "http://127.0.0.1:8787"},
    )
    assert spoof.status_code == 200
    sdata = spoof.json()
    assert sdata.get("status") == "needs_approval"
    assert sdata.get("tier") == 4 and sdata.get("click_only") is True


def test_widget_card_and_forge_workshop_ui_syntax_and_sandbox():
    html = (ROOT / "src/standalone/index.html").read_text(encoding="utf-8")
    wcard = (ROOT / "src/standalone/js/widget_card.js").read_text(encoding="utf-8")
    plugins = (ROOT / "src/standalone/js/views/plugins.js").read_text(encoding="utf-8")
    studio = (ROOT / "src/standalone/js/views/studio.js").read_text(encoding="utf-8")

    assert 'id="studioWidgetCard"' in html
    assert 'id="forgeGrid"' in html
    assert 'id="forgeWatchBtn"' in html
    # Review Focus #2: pure sandbox="" (zero allow-scripts) + no-referrer
    assert 'sandbox=""' in wcard and 'referrerpolicy="no-referrer"' in wcard
    assert "forgeRun" in plugins and "forgeWatch" in plugins
    assert "deep_think_voice" in studio and "switchModel" in studio

    for rel in (
        "src/standalone/js/widget_card.js",
        "src/standalone/js/api.js",
        "src/standalone/js/main.js",
        "src/standalone/js/views/plugins.js",
        "src/standalone/js/views/studio.js",
        "src/standalone/js/views/settings.js",
    ):
        proc = subprocess.run(["node", "--check", str(ROOT / rel)], capture_output=True, text=True)
        assert proc.returncode == 0, f"{rel}: {proc.stderr}"
