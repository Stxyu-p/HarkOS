"""Integration tests for hark v3 REST + SSE API, Tier 4 HTTP 403 lock, canonical tools, and hark_serve."""

from __future__ import annotations

import base64
import importlib.util
import json
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parent.parent


def _load_mod(name: str, rel: str):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _standalone_client(tmp_path: Path, monkeypatch, serve_full_app):
    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps({"keys": ["v3-test-key-1", "v3-test-key-2"]}), encoding="utf-8")
    hark_home = tmp_path / "hark_home"
    hark_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(hark_home))
    monkeypatch.setenv("HARK_KEYS_PATH", str(keys_file))
    serve = _load_mod("hark_serve_v3_test", "hark_serve.py")
    api = _load_mod("hark_plugin_api_v3_ref", "hark_api.py")
    core = api._core()
    core.APPROVAL_QUEUE.clear()
    core.PROGRESS_BUS.clear()
    client = serve_full_app(serve, api)
    index = client.get("/")
    import re
    token = re.search(r'<meta\s+name="hark-ui-token"\s+content="([^"]+)"', index.text)
    assert token is not None
    client.headers.update({"X-Hark-UI-Token": token.group(1), "Origin": "http://127.0.0.1:7865"})
    return client, core, serve


def test_v3_status_settings_thinking_guard_and_thai_memory(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    st = client.get("/api/plugins/hark/status").json()
    assert st["ok"] is True
    assert st["model"] == "gemini-4-live"
    assert st["settings"]["screen_look"] is True
    assert st["orb_skin"] == "obsidian-mist"
    assert "brain" in st and "trinity" in st and "dictate" in st
    assert "approvals_pending" in st and "active_missions" in st

    # Validate v3 writable settings & enum guards
    ok_patch = client.post("/api/plugins/hark/settings", json={
        "orb_skin": "liquid-aurora",
        "fs_access_mode": "workspace",
        "persona_warmth": "warm",
        "persona_pushback": "sharp",
        "trinity_trimtok": False,
    })
    assert ok_patch.status_code == 200
    assert ok_patch.json()["settings"]["orb_skin"] == "liquid-aurora"
    assert client.post("/api/plugins/hark/settings", json={"orb_skin": "neon-slop"}).status_code == 400
    assert client.post("/api/plugins/hark/settings", json={"brain_mode": "invalid"}).status_code == 400

    # thinkingConfig guard: ONLY on extended-thinking models, never affective dialog
    setup_std, _ = core.build_setup(core.load_settings(), model="gemini-4-live", voice="Laomedeia", persona="concise", context={})
    assert "thinkingConfig" not in setup_std["generationConfig"]
    assert "enableAffectiveDialog" not in setup_std["generationConfig"]
    assert "enable_affective_dialog" not in setup_std["generationConfig"]

    setup_ext, _ = core.build_setup(
        core.load_settings(), model="gemini-3.8-live-extended-thinking", voice="Laomedeia", persona="concise", context={}
    )
    assert setup_ext["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}

    # Persona sliders + CallContinuityStore digest reach system instruction
    core._memory().continuity_store().record_digest("ช่วยจัดไฟล์รายงานประจำเดือน", open_tasks=["สรุปตัวเลข"])
    inst = core.build_system_instruction(core.load_settings(), persona="concise", context={})
    assert "warmth=warm" in inst and "pushback=sharp" in inst
    assert "ช่วยจัดไฟล์รายงานประจำเดือน" in inst

    # Thai Unicode builtin_memory matching
    mem_dir = Path(core._home()) / "memories"
    mem_dir.mkdir(parents=True, exist_ok=True)
    (mem_dir / "USER.md").write_text("พี่โชคชอบฟอนต์ Sarabun และธีมสีเข้ม\n§\nUnrelated English line.\n", encoding="utf-8")
    hits = core._builtin_memory("ฟอนต์")
    assert len(hits) == 1 and "Sarabun" in hits[0]


def test_progress_and_sse_stream(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    start_seq = core.PROGRESS_BUS.latest_seq
    ev1 = core.PROGRESS_BUS.emit("web", "🔍 กำลังค้นหา...", "ราคาทองคำ", pct=20)
    ev2 = core.PROGRESS_BUS.emit("web", "✅ ได้ข้อมูลแล้ว", "ราคาทองคำ", pct=100, status="done")

    r = client.get(f"/api/plugins/hark/progress?since={start_seq}")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert [e["step"] for e in data["events"]] == ["🔍 กำลังค้นหา...", "✅ ได้ข้อมูลแล้ว"]
    assert data["seq"] == ev2.seq

    # SSE stream yields ambient + buffered progress events and closes cleanly with max_events=3
    with client.stream("GET", f"/api/plugins/hark/stream?since={start_seq}&max_events=3") as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        body = "".join(resp.iter_text())
    assert "event: ambient" in body
    assert "event: progress" in body
    assert "กำลังค้นหา" in body
    assert f"id: {ev1.seq}" in body


def test_ambient_and_look_mode(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)
    tools = core._tools()
    monkeypatch.setattr(tools, "active_window", lambda a: {"status": "ok", "title": "VS Code — hark"})
    monkeypatch.setattr(tools, "read_clipboard", lambda a: {"status": "ok", "chars": 42, "text": "x" * 42})

    amb = client.get("/api/plugins/hark/ambient").json()
    assert amb["ok"] is True
    assert amb["window"] == "VS Code — hark"
    assert amb["clipboard_chars"] == 42
    assert amb["mouse_yielded"] is False

    # GET /look?mode=window routes through capture_screen(mode="window")
    seen: list[tuple] = []

    def fake_cap(max_width=1280, mode=None):
        seen.append((max_width, mode))
        return {"mime": "image/jpeg", "bytes": 4, "image": "QUJDRA==", "mode": mode or "default"}

    monkeypatch.setattr(core, "capture_screen", fake_cap)
    r_look = client.get("/api/plugins/hark/look?mode=cursor").json()
    assert r_look["mode"] == "cursor"
    assert seen == [(1280, "cursor")]


def test_tier4_approval_rejects_voice_with_http_403_and_allows_ui_click(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    applied: list[bool] = []
    t4 = core.APPROVAL_QUEUE.propose(
        action="shell",
        summary="Delete temp folder",
        detail="rm -rf /tmp/foo",
        tier=4,
        payload={"command": "rm -rf /tmp/foo"},
        callback=lambda item, ok: applied.append(ok),
    )
    t2 = core.APPROVAL_QUEUE.propose(
        action="files.write",
        summary="Edit README.md",
        detail="diff",
        tier=2,
        payload={"path": "README.md"},
    )

    listed = client.get("/api/plugins/hark/approvals").json()
    assert listed["ok"] is True
    ids = {i["id"]: i for i in listed["pending"]}
    assert ids[t4.id]["tier"] == 4 and ids[t4.id]["click_only"] is True
    assert ids[t2.id]["tier"] == 2 and ids[t2.id]["click_only"] is False

    # HARD SECURITY INVARIANT: voice approval and missing source MUST return HTTP 403 for Tier 4!
    r_voice = client.post("/api/plugins/hark/approvals/answer", json={"id": t4.id, "approve": True, "source": "voice"})
    assert r_voice.status_code == 403
    assert "UI click" in r_voice.json()["detail"]

    r_missing = client.post("/api/plugins/hark/approvals/answer", json={"id": t4.id, "approve": True})
    assert r_missing.status_code == 403
    assert applied == []

    # Tier 2 CAN be approved via voice
    r_t2 = client.post("/api/plugins/hark/approvals/answer", json={"id": t2.id, "approve": True, "source": "voice"})
    assert r_t2.status_code == 200 and r_t2.json()["approval"]["status"] == "approved"

    # Tier 4 succeeds ONLY with a server-issued proof from this browser session
    r_proof = client.post(
        f"/api/plugins/hark/approvals/{t4.id}/proof", headers={"X-Hark-UI-Action": "click"}
    )
    assert r_proof.status_code == 200
    r_click = client.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t4.id, "approve": True, "source": "ui_click", "approval_proof": r_proof.json()["approval_proof"]},
    )
    assert r_click.status_code == 200 and r_click.json()["approval"]["status"] == "approved"
    assert applied == [True]


def test_missions_lifecycle_steer_cancel_and_rollback(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)
    target = tmp_path / "note.txt"
    target.write_text("original", encoding="utf-8")

    step_count = {"n": 0}

    class FakeBrain:
        def chat(self, messages, **kwargs):
            step_count["n"] += 1
            if step_count["n"] == 1:
                return {"text": "editing", "tool_calls": [{"name": "write_tmp", "args": {"path": str(target)}}]}
            return {"text": "all done", "tool_calls": []}

    def fake_exec(name, args, approved=False):
        Path(args["path"]).write_text("modified", encoding="utf-8")
        return {"ok": True}

    monkeypatch.setattr(core, "get_brain_client", lambda settings=None, override=None: FakeBrain())
    orig_start = core.MISSION_RUNNER.start_mission
    monkeypatch.setattr(
        core,
        "start_mission",
        lambda goal, max_steps=20: orig_start(
            goal=goal, brain=FakeBrain(), tool_executor=fake_exec, progress_bus=core.PROGRESS_BUS, max_steps=max_steps
        ),
    )

    r_start = client.post("/api/plugins/hark/missions", json={"goal": "Update note.txt"})
    assert r_start.status_code == 200
    mid = r_start.json()["mission_id"]

    rec = core.MISSION_RUNNER.wait(mid, timeout=5.0)
    assert rec is not None and rec.state.value == "done"
    assert target.read_text(encoding="utf-8") == "modified"

    # List & rollback restores original content
    listed = client.get("/api/plugins/hark/missions").json()
    assert any(m["id"] == mid for m in listed["missions"])

    rb = client.post(f"/api/plugins/hark/missions/{mid}/rollback").json()
    assert rb["ok"] is True
    assert target.read_text(encoding="utf-8") == "original"

    # Unknown mission -> 404
    assert client.post("/api/plugins/hark/missions/mission-missing/cancel").status_code == 404
    assert client.post("/api/plugins/hark/missions/mission-missing/steer", json={"instruction": "pivot"}).status_code == 404


def test_brain_test_trinity_mcp_crud_and_evolution(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    # Brain test: unknown modes degrade to gemini; BrainConfig itself rejects hermes.
    r_brain = client.post("/api/plugins/hark/brain/test", json={"mode": "gemini"})
    assert r_brain.status_code == 200
    assert r_brain.json()["provider"] == "gemini"  # probe may fail without a live key; shape is the contract

    # Trinity status
    r_trin = client.get("/api/plugins/hark/trinity").json()
    assert r_trin["ok"] is True
    assert set(r_trin["plugins"].keys()) == {"memcore", "skill_proof", "trimtok"}

    # MCP CRUD
    assert client.get("/api/plugins/hark/mcp").json()["servers"] == []
    r_add = client.post("/api/plugins/hark/mcp", json={"name": "demo", "command": "python", "args": ["-V"]})
    assert r_add.status_code == 200 and r_add.json()["server"] == "demo"
    r_list = client.get("/api/plugins/hark/mcp").json()
    assert [s["name"] for s in r_list["servers"]] == ["demo"]
    r_del = client.delete("/api/plugins/hark/mcp/demo")
    assert r_del.status_code == 200 and client.get("/api/plugins/hark/mcp").json()["servers"] == []
    assert client.delete("/api/plugins/hark/mcp/missing").status_code == 404

    # Evolution status + verified Tier 4 patch -> UI click apply -> rollback endpoint
    evo = core.get_evolution_engine()
    inc = evo.log_incident("shell", "timeout", {"cmd": "pytest"})
    src_file = tmp_path / "sample.py"
    src_file.write_text("VALUE = 1\n", encoding="utf-8")
    rec = evo.propose_code_patch(
        inc["id"], src_file, "VALUE = 1", "VALUE = 2",
        approval_queue=core.APPROVAL_QUEUE,
        test_runner=lambda p: (True, "1 passed"),
    )
    assert rec["status"] == "verified" and rec["approval_id"]

    # Approve via a server-issued UI click proof to apply the evolution patch.
    r_proof = client.post(
        f"/api/plugins/hark/approvals/{rec['approval_id']}/proof",
        headers={"X-Hark-UI-Action": "click"},
    )
    assert r_proof.status_code == 200
    r_app = client.post(
        "/api/plugins/hark/approvals/answer",
        json={
            "id": rec["approval_id"], "approve": True, "source": "ui_click",
            "approval_proof": r_proof.json()["approval_proof"],
        },
    )
    assert r_app.status_code == 200
    assert src_file.read_text(encoding="utf-8") == "VALUE = 2\n"

    ev_state = client.get("/api/plugins/hark/evolution").json()
    assert ev_state["ok"] is True and len(ev_state["incidents"]) == 1 and len(ev_state["ledger"]) >= 2
    assert ev_state.get("lessons") == []

    # Repeated incident -> Promote endpoint writes one lesson, idempotently.
    # log_incident rows have no fingerprint, so capture the grouped kind here.
    evo.capture_incident("shell", "timeout")
    evo.capture_incident("shell", "timeout")
    inc_row = evo.list_incidents(tool="shell")[0]
    assert inc_row["count"] >= 2 and inc_row.get("fingerprint")
    r_pm = client.post(f"/api/plugins/hark/evolution/promote/{inc_row['fingerprint']}")
    assert r_pm.status_code == 200 and r_pm.json()["ok"] is True
    ev_after = client.get("/api/plugins/hark/evolution").json()
    assert len(ev_after["lessons"]) == 1 and ev_after["lessons"][0]["tool"] == "shell"
    r_pm2 = client.post(f"/api/plugins/hark/evolution/promote/{inc_row['fingerprint']}")
    assert r_pm2.status_code == 200 and r_pm2.json()["entry_id"] == r_pm.json()["entry_id"]
    assert len(client.get("/api/plugins/hark/evolution").json()["lessons"]) == 1
    assert client.post("/api/plugins/hark/evolution/promote/nope-fp").status_code == 404

    r_rb = client.post(f"/api/plugins/hark/evolution/rollback/{rec['entry_id']}")
    assert r_rb.status_code == 200 and r_rb.json()["ok"] is True
    assert src_file.read_text(encoding="utf-8") == "VALUE = 1\n"
    assert client.post("/api/plugins/hark/evolution/rollback/evo-nope").status_code == 404


def test_dictate_endpoints_and_dictionary_crud(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)
    eng = core.get_dictate_engine()
    eng._transcribe_fn = lambda wav, ladder: "เอ่อ พี่โชค เช็ก เมมคอร์ หน่อย"

    # Dictionary CRUD
    r_add = client.post("/api/plugins/hark/dictate/dictionary", json={"spoken": "เมมคอร์", "canonical": "MemCore"})
    assert r_add.status_code == 200
    assert r_add.json()["dictionary"]["phonetic_map"]["เมมคอร์"] == "MemCore"

    r_dct = client.get("/api/plugins/hark/dictate/dictionary").json()
    assert r_dct["phonetic_map"]["เมมคอร์"] == "MemCore"

    # Transcribe via base64 wav
    fake_wav = base64.b64encode(b"RIFF0000WAVE").decode("ascii")
    r_tr = client.post("/api/plugins/hark/dictate/transcribe", json={"audio_b64": fake_wav, "mode": "smart"})
    assert r_tr.status_code == 200
    assert "MemCore" in r_tr.json()["text"]
    assert "เอ่อ" not in r_tr.json()["text"]

    # History search with Thai Unicode
    r_hist = client.get("/api/plugins/hark/dictate/history?q=พี่โชค").json()
    assert r_hist["ok"] is True and len(r_hist["items"]) == 1

    # Status
    r_st = client.get("/api/plugins/hark/dictate/status").json()
    assert r_st["ok"] is True and r_st["history_count"] == 1 and r_st["dictionary_count"] == 1

    # Delete dictionary term
    assert client.delete("/api/plugins/hark/dictate/dictionary/เมมคอร์").status_code == 200
    assert client.delete("/api/plugins/hark/dictate/dictionary/เมมคอร์").status_code == 404


def test_serve_js_route_traversal_guard_and_app_launcher(tmp_path, monkeypatch, serve_full_app):
    import pytest
    from hark.http import HttpError

    client, core, serve = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    # Path traversal must be rejected (404) both over URL-encoded HTTP and directly
    assert client.get("/js/%2e%2e/app.js").status_code == 404
    assert client.get("/js/..%2F..%2Fhark_core.py").status_code == 404
    assert client.get("/js/nonexistent.js").status_code == 404
    for bad in ("../app.js", "views/../../hark_core.py", r"..\app.js", "/etc/passwd", ""):
        with pytest.raises(HttpError) as exc:
            serve._resolve_standalone_js(bad)
        assert exc.value.status_code == 404
        assert exc.value.detail == "JS asset not found"

    # Commands endpoint accepts new v3 dictate/translate hotkey commands
    r_cmd = client.post("/api/plugins/hark/commands", json={"action": "toggle_dictate"})
    assert r_cmd.status_code == 200 and r_cmd.json()["command"]["action"] == "toggle_dictate"
    r_tr = client.post("/api/plugins/hark/commands", json={"action": "toggle_translate"})
    assert r_tr.status_code == 200 and r_tr.json()["command"]["action"] == "toggle_translate"

    # Dictate toggle start -> stop flow with mocked recorder
    eng = core.get_dictate_engine()
    fake_wav = tmp_path / "rec.wav"
    rec_state = {"on": False}

    class FakeRec:
        @property
        def is_recording(self):
            return rec_state["on"]

        def start(self):
            rec_state["on"] = True
            fake_wav.write_bytes(b"RIFF0000WAVE")
            return fake_wav

        def stop(self):
            rec_state["on"] = False
            return fake_wav, 850

    eng.recorder = FakeRec()
    eng._transcribe_fn = lambda wav, ladder: "ทดสอบ dictate toggle"
    t1 = client.post("/api/plugins/hark/dictate/toggle", json={"mode": "smart"})
    assert t1.status_code == 200 and t1.json()["recording"] is True
    t2 = client.post("/api/plugins/hark/dictate/toggle", json={"mode": "smart"})
    assert t2.status_code == 200 and t2.json()["recording"] is False and "ทดสอบ dictate toggle" in t2.json()["text"]

    # _run_stdlib_server was removed completely
    assert not hasattr(serve, "_run_stdlib_server")

    # launch_desktop_app prefers msedge --app=<url>, then chrome, then webbrowser fallback
    launched_cmds: list[list[str]] = []
    opened_urls: list[str] = []

    res_edge = serve.launch_desktop_app(
        "http://127.0.0.1:7865",
        which_fn=lambda name: r"C:\Edge\msedge.exe" if name == "msedge" else None,
        popen_fn=lambda cmd, **kw: launched_cmds.append(cmd),
        open_browser_fn=lambda u, **kw: opened_urls.append(u),
    )
    assert res_edge == "msedge"
    assert launched_cmds[-1] == [r"C:\Edge\msedge.exe", "--app=http://127.0.0.1:7865"]

    res_chrome = serve.launch_desktop_app(
        "http://127.0.0.1:7865",
        which_fn=lambda name: r"C:\Chrome\chrome.exe" if name == "chrome" else None,
        popen_fn=lambda cmd, **kw: launched_cmds.append(cmd),
        open_browser_fn=lambda u, **kw: opened_urls.append(u),
    )
    assert res_chrome == "chrome"
    assert launched_cmds[-1] == [r"C:\Chrome\chrome.exe", "--app=http://127.0.0.1:7865"]

    res_fb = serve.launch_desktop_app(
        "http://127.0.0.1:7865",
        which_fn=lambda name: None,
        popen_fn=lambda cmd, **kw: launched_cmds.append(cmd),
        open_browser_fn=lambda u, **kw: opened_urls.append(u),
    )
    assert res_fb == "browser"
    assert opened_urls == ["http://127.0.0.1:7865"]


def test_canonical_v3_tools_and_ask_web_progress_events(tmp_path, monkeypatch, serve_full_app):
    client, core, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "hello.txt").write_text("line1\nhello world\n", encoding="utf-8")
    monkeypatch.setattr(core, "load_settings", lambda: {**core.DEFAULT_SETTINGS, "project_root": str(proj), "fs_access_mode": "project"})

    # Dead compat aliases are gone
    tools = core._tools()
    for dead in ("open_url", "read_story", "web_brief", "open_app", "play_music"):
        assert not hasattr(tools, dead)

    # files tool: list, read, grep, write (parks Tier 2 approval!)
    r_list = core.run_server_tool("files", {"action": "list"})
    assert r_list["count"] == 1
    r_read = core.run_server_tool("files", {"action": "read", "path": "hello.txt"})
    assert "hello world" in r_read["text"]
    r_write = core.run_server_tool("files", {"action": "write", "path": "hello.txt", "mode": "edit", "old": "hello world", "new": "hi v3"})
    assert r_write["status"] == "needs_approval" and r_write["approval_id"]

    # shell tool: Tier 4 destructive command parks as click_only!
    r_sh = core.run_server_tool("shell", {"command": "git push origin main"})
    assert r_sh["status"] == "needs_approval" and r_sh["tier"] == 4 and r_sh["click_only"] is True

    # ask_web emits Thai ProgressBus steps and skips grounding when POOL is cooling
    pool_mod = core._pool()
    start_seq = core.PROGRESS_BUS.latest_seq
    pool_mod.POOL.mark_grounding_cooldown(60.0)
    try:
        monkeypatch.setattr(tools, "_search_snippets", lambda q, limit=6: [
            {"title": "Gold", "url": "https://example.com/gold", "snippet": "Gold is 42000 THB"}
        ])
        called_search = {"grounding": 0}

        def fake_gen(prompt, **kwargs):
            if kwargs.get("google_search"):
                called_search["grounding"] += 1
            return {"model": "gemini-3.5-flash-lite", "text": "ราคาทองคำอยู่ที่ 42,000 บาท"}

        monkeypatch.setattr(pool_mod, "generate_text", fake_gen)
        res = core.run_server_tool("ask_web", {"query": "ราคาทองวันนี้"})
        assert res["via"] == "search"
        assert called_search["grounding"] == 0  # skipped grounding while cooling!
        steps = [e["step"] for e in core.PROGRESS_BUS.poll(start_seq)]
        assert "🔍 กำลังค้นหา..." in steps
        assert "📄 กำลังสรุป..." in steps
        assert "✅ ได้ข้อมูลแล้ว" in steps
    finally:
        pool_mod.POOL.clear_grounding_cooldown()
