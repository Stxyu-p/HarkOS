"""Tests for Wave 3A: Complete Settings, Live Hotkey Rebinding, Identity, Mika Persona & Orb Endpoints."""

from __future__ import annotations

import base64
import importlib.util
import json
from pathlib import Path
import sys
import threading
import types

import pytest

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
    keys_file.write_text(json.dumps({"keys": ["w3a-key-1"]}), encoding="utf-8")
    hark_home = tmp_path / "hark_home"
    hark_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(hark_home))
    monkeypatch.setenv("HARK_KEYS_PATH", str(keys_file))
    serve = _load_mod("hark_serve_w3a_test", "hark_serve.py")
    api = serve._load_plugin_api()
    core = api._core()
    core.APPROVAL_QUEUE.clear()
    core.PROGRESS_BUS.clear()
    api.register_hotkey_hooks(rebind_fn=None, status_fn=None)
    client = serve_full_app(serve, api)
    import re
    index = client.get("/")
    token = re.search(r'<meta\s+name="hark-ui-token"\s+content="([^"]+)"', index.text)
    assert token is not None
    client.headers.update({"X-Hark-UI-Token": token.group(1), "Origin": "http://127.0.0.1:7865"})
    return client, core, api, serve


# ── 1. GlobalHotkeyListener.rebind() (mocked Win32) ─────────────────────────────────────────────

def test_global_hotkey_listener_rebind_and_conflict_tracking(monkeypatch):
    hk = _load_mod("hark_hotkey_w3a", "hark/tools/hotkey.py")
    assert {"toggle_orb", "point_ask"} <= hk.VALID_COMMANDS

    # Mock Win32 user32 & kernel32 so the listener thread runs cleanly in unit tests
    state = {
        "next_tid": 1000,
        "threads": {},
        "conflict_vks": {ord("M")},  # simulate Alt+Shift+M already taken by another app
        "unregistered": [],
    }

    class FakeUser32:
        def RegisterHotKey(self, hwnd, hk_id, mods, vk):
            if vk in state["conflict_vks"]:
                return 0
            return 1

        def UnregisterHotKey(self, hwnd, hk_id):
            state["unregistered"].append(hk_id)
            return 1

        def GetMessageW(self, msg_ptr, hwnd, fmin, fmax):
            tid = threading.get_ident()
            ev = state["threads"].get(tid)
            if ev is not None:
                ev.wait(timeout=2.0)
            return 0  # WM_QUIT

        def PostThreadMessageW(self, tid, msg, wp, lp):
            ev = state["threads"].get(tid)
            if ev is not None:
                ev.set()
            return 1

    class FakeKernel32:
        def GetCurrentThreadId(self):
            tid = threading.get_ident()
            state["threads"].setdefault(tid, threading.Event())
            return tid

    fake_windll = types.SimpleNamespace(user32=FakeUser32(), kernel32=FakeKernel32())
    monkeypatch.setattr(hk.os, "name", "nt")
    monkeypatch.setattr(hk.ctypes, "windll", fake_windll, raising=False)

    listener = hk.GlobalHotkeyListener(
        {
            "toggle_call": "alt+shift+h",
            "toggle_mute": "alt+shift+m",  # conflicts (vk=M)
            "toggle_orb": "badcombo",      # invalid spec
        },
        on_action=lambda a: None,
    )
    bound = listener.start()
    try:
        assert bound == {"toggle_call": "alt+shift+h"}
        assert "toggle_mute" in listener.failed and "Conflict" in listener.failed["toggle_mute"]
        assert "toggle_orb" in listener.failed and "at least one modifier" in listener.failed["toggle_orb"]

        # Live rebind resolves conflict & registers toggle_orb + point_ask
        state["conflict_vks"].clear()
        res = listener.rebind({
            "toggle_call": "ctrl+alt+h",
            "toggle_orb": "alt+shift+o",
            "point_ask": "alt+shift+a",
        })
        assert state["unregistered"], "old hotkeys should be unregistered before rebinding"
        assert res["registered"] == {
            "toggle_call": "ctrl+alt+h",
            "toggle_orb": "alt+shift+o",
            "point_ask": "alt+shift+a",
        }
        assert res["failed"] == {}
    finally:
        listener.stop()


# ── 2. New Settings Defaults, Identity, First-Class Mika Persona & Custom Personas ──────────────

def test_wave3a_settings_defaults_identity_and_first_class_mika(tmp_path, monkeypatch, serve_full_app):
    client, core, _, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    # Zero hardcoded personal user names in hark_core.py
    core_src = (ROOT / "hark_core.py").read_text(encoding="utf-8")
    assert "พี่โชค" not in core_src

    # Verify new defaults
    s = core.load_settings()
    assert s["user_name"] == ""
    assert s["agent_name"] == ""
    assert s["primary_language"] == "auto"
    assert s["hotkeys_enabled"] is True
    assert s["hotkey_call"] == "alt+shift+h"
    assert s["hotkey_mute"] == "alt+shift+m"
    assert s["hotkey_dictate"] == "alt+shift+d"
    assert s["hotkey_translate"] == "alt+shift+t"
    assert s["hotkey_orb"] == "alt+shift+o"
    assert s["hotkey_point_ask"] == "alt+shift+a"
    assert s["dictate_default_mode"] == "smart"
    assert s["dictate_restore_clipboard"] is True
    assert s["tts_voice"] == "auto"
    assert s["mission_max_steps"] == 20
    assert s["evolution_auto_capture"] is True
    assert s["orb_floating"] is False  # lazy OFF by default
    assert s["orb_gestures"] is True

    # mission_max_steps validation (5..40) & enums
    with pytest.raises(ValueError, match="must be 5-40"):
        core.save_settings({"mission_max_steps": 3})
    with pytest.raises(ValueError, match="must be 5-40"):
        core.save_settings({"mission_max_steps": 99})
    with pytest.raises(ValueError, match="primary_language"):
        core.save_settings({"primary_language": "klingon"})
    with pytest.raises(ValueError, match="tts_voice"):
        core.save_settings({"tts_voice": "invalid-voice"})

    # First-class built-in Mika persona
    assert "mika" in core.BUILTIN_PERSONAS
    mika = core.BUILTIN_PERSONAS["mika"]
    assert mika["label"] == "Mika (มิกะ)"
    assert mika["self_name"] == "มิกะ"
    assert mika["default_voice"] == "Callirrhoe"
    assert "{user_name}" in mika["style"]

    # When user_name is empty, {user_name} renders cleanly without leaking raw placeholder
    inst_anon = core.build_system_instruction(s, persona="mika", context={})
    assert "{user_name}" not in inst_anon
    assert "Your name is มิกะ" in inst_anon
    assert "Primary language: auto" in inst_anon

    # When user_name and primary_language=th are set, they inject cleanly
    s2 = core.save_settings({"user_name": "Alex", "primary_language": "th", "agent_name": "Nova"})
    inst_mika = core.build_system_instruction(s2, persona="mika", context={})
    assert 'Address the user as "Alex".' in inst_mika
    assert "speaking with Alex" in inst_mika
    assert "Your name is มิกะ" in inst_mika  # persona self_name overrides settings.agent_name
    assert "Thai-first" in inst_mika

    # Non-mika persona without self_name falls back to settings.agent_name ("Nova")
    inst_hermes = core.build_system_instruction(s2, persona="hermes", context={})
    assert "Your name is Nova" in inst_hermes

    # primary_language="en"
    s3 = core.save_settings({"primary_language": "en"})
    assert "English-first" in core.build_system_instruction(s3, persona="hermes", context={})

    # Custom persona with optional self_name & backward compat with string and {label, style}
    r_p = client.post("/api/plugins/hark/persona", json={
        "name": "aisha",
        "label": "Aisha (ไอช่า)",
        "self_name": "ไอช่า",
        "style": "Calm architectural voice.",
    })
    assert r_p.status_code == 200
    tbl = core.personas()
    assert tbl["aisha"]["self_name"] == "ไอช่า"
    assert tbl["aisha"]["label"] == "Aisha (ไอช่า)"
    assert "Your name is ไอช่า" in core.build_system_instruction(core.load_settings(), persona="aisha", context={})

    # Backward compatibility with plain string & {label, style} entries
    compat_tbl = core.personas({
        **core.DEFAULT_SETTINGS,
        "custom_personas": {
            "legacy": "Just a raw string.",
            "dict_no_self": {"label": "Dict One", "style": "Dict without self_name."},
        },
    })
    assert compat_tbl["legacy"]["style"] == "Just a raw string."
    assert compat_tbl["dict_no_self"]["label"] == "Dict One"
    assert "self_name" not in compat_tbl["dict_no_self"]


# ── 3. Export & Import Settings (Secret Stripping) ──────────────────────────────────────────────

def test_export_and_import_settings_strip_secrets(tmp_path, monkeypatch, serve_full_app):
    client, core, _, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    core.save_settings({
        "user_name": "Sam",
        "brain_api_key": "sk-super-secret-value",
        "orb_skin": "liquid-aurora",
        "mission_max_steps": 30,
    })

    exported = core.export_settings()
    assert "brain_api_key" not in exported
    assert "api_key" not in exported
    assert "sk-super-secret-value" not in json.dumps(exported)
    assert exported["user_name"] == "Sam"
    assert exported["mission_max_steps"] == 30

    r_exp = client.get("/api/plugins/hark/settings/export")
    assert r_exp.status_code == 200
    exp_body = r_exp.json()
    assert exp_body["ok"] is True
    assert "brain_api_key" not in exp_body["settings"]
    assert "api_key" not in exp_body["settings"]

    # Import ignores unknown & secret keys while applying safe writable subset
    r_imp = client.post("/api/plugins/hark/settings/import", json={
        "settings": {
            "user_name": "Jordan",
            "primary_language": "th",
            "mission_max_steps": 15,
            "api_key": "should-be-ignored",
            "brain_api_key": "also-ignored",
            "unknown_hack_flag": True,
        }
    })
    assert r_imp.status_code == 200
    imp_s = r_imp.json()["settings"]
    assert imp_s["user_name"] == "Jordan"
    assert imp_s["primary_language"] == "th"
    assert imp_s["mission_max_steps"] == 15
    # Original secret was NOT overwritten by import payload
    assert imp_s["brain_api_key"] == "sk-super-secret-value"
    assert "unknown_hack_flag" not in imp_s


# ── 4. GET/POST /hotkeys with Live Rebind Hook ──────────────────────────────────────────────────

def test_hotkeys_endpoints_live_rebind(tmp_path, monkeypatch, serve_full_app):
    client, _, api, serve = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    rebind_calls: list[tuple[bool, dict[str, str]]] = []

    class FakeListener:
        def __init__(self):
            self.registered = {"toggle_call": "alt+shift+h"}
            self.failed = {}

        def rebind(self, new_bindings):
            rebind_calls.append((True, dict(new_bindings)))
            self.registered = {k: v for k, v in new_bindings.items() if v and k != "toggle_mute"}
            self.failed = {"toggle_mute": "Conflict"} if new_bindings.get("toggle_mute") else {}
            return {"registered": dict(self.registered), "failed": dict(self.failed)}

        def stop(self):
            rebind_calls.append((False, {}))
            self.registered = {}
            self.failed = {}

        def status(self):
            return {"registered": dict(self.registered), "failed": dict(self.failed)}

    fake = FakeListener()
    serve.attach_hotkey_listener(api, fake)

    r_get = client.get("/api/plugins/hark/hotkeys")
    assert r_get.status_code == 200
    g = r_get.json()
    assert g["ok"] is True and g["enabled"] is True
    assert g["bindings"]["toggle_orb"] == "alt+shift+o"
    assert g["bindings"]["point_ask"] == "alt+shift+a"
    assert g["registered"] == {"toggle_call": "alt+shift+h"}

    r_post = client.post("/api/plugins/hark/hotkeys", json={
        "enabled": True,
        "bindings": {"toggle_call": "ctrl+alt+h", "toggle_orb": "ctrl+alt+o"},
    })
    assert r_post.status_code == 200
    p = r_post.json()
    assert p["ok"] is True
    assert p["bindings"]["toggle_call"] == "ctrl+alt+h"
    assert p["registered"]["toggle_call"] == "ctrl+alt+h"
    assert p["registered"]["toggle_orb"] == "ctrl+alt+o"
    assert "toggle_mute" in p["failed"]

    # Disabling hotkeys stops listener cleanly
    r_off = client.post("/api/plugins/hark/hotkeys", json={"enabled": False})
    assert r_off.status_code == 200
    assert r_off.json()["enabled"] is False
    assert r_off.json()["registered"] == {}
    assert rebind_calls[-1][0] is False


# ── 5. POST /orb/drop (Secret Blocklist + Text File + Base64 Upload) ────────────────────────────

def test_orb_drop_blocklist_and_summaries(tmp_path, monkeypatch, serve_full_app):
    client, core, _, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    proj = tmp_path / "proj"
    proj.mkdir()
    doc = proj / "notes.md"
    doc.write_text("# Sprint Plan\nShip Wave 3A cleanly.\n", encoding="utf-8")
    secret = proj / ".env"
    secret.write_text("API_KEY=top-secret-do-not-read\n", encoding="utf-8")
    core.save_settings({"project_root": str(proj), "fs_access_mode": "project"})

    # 1. Secret file path MUST be blocked with HTTP 403 and emit 'fail'
    s0 = core.PROGRESS_BUS.latest_seq
    r_sec = client.post("/api/plugins/hark/orb/drop", json={"paths": [str(secret)]})
    assert r_sec.status_code == 403
    assert "secret blocklist" in r_sec.json()["detail"].lower()
    assert "top-secret-do-not-read" not in r_sec.text
    assert any(e["step"] == "fail" for e in core.PROGRESS_BUS.poll(s0))

    # 2. Secret filename via browser base64 upload MUST also be blocked (403)
    r_sec_b64 = client.post("/api/plugins/hark/orb/drop", json={
        "name": "keys.json",
        "content_b64": base64.b64encode(b'{"keys":["x"]}').decode("ascii"),
    })
    assert r_sec_b64.status_code == 403

    # 3. Normal text file path succeeds and emits scanning -> pass
    s1 = core.PROGRESS_BUS.latest_seq
    r_ok = client.post("/api/plugins/hark/orb/drop", json={"paths": [str(doc)], "prompt": "Summarize"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert "notes.md" in body["summary"]
    assert "Sprint Plan" in body["summary"]
    assert len(body["files"]) == 1 and body["files"][0]["lines"] == 2
    assert body["mission_id"] == ""
    steps = [e["step"] for e in core.PROGRESS_BUS.poll(s1)]
    assert "scanning" in steps and "pass" in steps

    # 4. Browser Studio Orb base64 text & image drop
    r_b64 = client.post("/api/plugins/hark/orb/drop", json={
        "name": "todo.txt",
        "mime": "text/plain",
        "content_b64": base64.b64encode("Line one\nLine two\n".encode("utf-8")).decode("ascii"),
    })
    assert r_b64.status_code == 200
    assert r_b64.json()["ok"] is True and "todo.txt" in r_b64.json()["summary"]

    r_img = client.post("/api/plugins/hark/orb/drop", json={
        "name": "shot.png",
        "mime": "image/png",
        "content_b64": base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii"),
    })
    assert r_img.status_code == 200
    assert r_img.json()["files"][0]["kind"] == "image"


# ── 6. POST /orb/point_ask ──────────────────────────────────────────────────────────────────────

def test_orb_point_ask_success_and_headless_fallback(tmp_path, monkeypatch, serve_full_app):
    client, core, _, _ = _standalone_client(tmp_path, monkeypatch, serve_full_app)
    import hark.tools.vision as vision_mod

    s0 = core.PROGRESS_BUS.latest_seq
    monkeypatch.setattr(vision_mod, "capture_smart", lambda mode="window", **kw: {
        "skipped": False,
        "mode": mode,
        "window": "VS Code — hark",
        "mime": "image/jpeg",
        "bytes": 128,
        "image": base64.b64encode(b"fake-jpeg").decode("ascii"),
    })
    r = client.post("/api/plugins/hark/orb/point_ask", json={"prompt": "What error is this?"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["mode"] == "cursor"
    assert body["window"] == "VS Code — hark"
    assert body["bytes"] == 128
    assert body["image"] == base64.b64encode(b"fake-jpeg").decode("ascii")
    steps = [e["step"] for e in core.PROGRESS_BUS.poll(s0)]
    assert "scanning" in steps and "pass" in steps

    # Headless failure returns clean ok=False JSON, never HTTP 500
    def _boom(mode="window", **kw):
        raise RuntimeError("No display available")

    monkeypatch.setattr(vision_mod, "capture_smart", _boom)
    r_fail = client.post("/api/plugins/hark/orb/point_ask", json={})
    assert r_fail.status_code == 200
    assert r_fail.json()["ok"] is False and "No display" in r_fail.json()["error"]


# ── 7. GET /overlay & POST /orb/overlay/toggle (mocked + lazy) & --overlay CLI flag ─────────────

def test_overlay_route_toggle_and_cli_flag(tmp_path, monkeypatch, serve_full_app):
    client, core, _, serve = _standalone_client(tmp_path, monkeypatch, serve_full_app)

    # CLI --overlay defaults to False (lazy zero-RAM when off)
    parsed_default = serve.build_arg_parser().parse_args([])
    assert parsed_default.overlay is False
    parsed_on = serve.build_arg_parser().parse_args(["--overlay"])
    assert parsed_on.overlay is True

    # GET /overlay serves src/standalone/overlay.html cleanly
    overlay_html_path = ROOT / "src" / "standalone" / "overlay.html"
    if overlay_html_path.is_file():
        r_ov = client.get("/overlay")
        assert r_ov.status_code == 200
        assert "text/html" in r_ov.headers.get("content-type", "")
    else:
        monkeypatch.setattr(
            serve,
            "_standalone_asset",
            lambda name: "<!doctype html><html><body>hark-overlay</body></html>" if name == "overlay.html" else "",
        )
        r_ov = client.get("/overlay")
        assert r_ov.status_code == 200 and "hark-overlay" in r_ov.text

    # POST /orb/overlay/toggle uses lazy hark.overlay.OVERLAY controller
    class FakeOverlay:
        def __init__(self):
            self.running = False
            self.on_drop = None
            self.on_toggle_call = None
            self.on_approval = None

        def start(self):
            self.running = True
            return True

        def stop(self):
            self.running = False
            return True

        def toggle(self):
            self.running = not self.running
            return self.running

        def is_running(self):
            return self.running

    fake_ov = FakeOverlay()
    fake_mod = types.ModuleType("hark.overlay")
    fake_mod.OVERLAY = fake_ov
    fake_mod.FloatingOrbOverlay = FakeOverlay
    monkeypatch.setitem(sys.modules, "hark.overlay", fake_mod)
    if "hark" in sys.modules:
        monkeypatch.setattr(sys.modules["hark"], "overlay", fake_mod, raising=False)

    r_on = client.post("/api/plugins/hark/orb/overlay/toggle", json={"enabled": True})
    assert r_on.status_code == 200 and r_on.json() == {"ok": True, "running": True}
    assert core.load_settings()["orb_floating"] is True
    assert fake_ov.on_drop is not None and fake_ov.on_toggle_call is not None

    r_tog = client.post("/api/plugins/hark/orb/overlay/toggle", json={})
    assert r_tog.status_code == 200 and r_tog.json() == {"ok": True, "running": False}
    assert core.load_settings()["orb_floating"] is False

    r_on2 = client.post("/api/plugins/hark/orb/overlay/toggle", json={})
    assert r_on2.status_code == 200 and r_on2.json() == {"ok": True, "running": True}

    r_off = client.post("/api/plugins/hark/orb/overlay/toggle", json={"enabled": False})
    assert r_off.status_code == 200 and r_off.json() == {"ok": True, "running": False}


def test_create_session_uses_effective_agent_name_for_persona(tmp_path, monkeypatch):
    import hark_core

    hark_home = tmp_path / "hark_home"
    hark_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HARK_HOME", str(hark_home))
    monkeypatch.setattr(hark_core, "resolve_api_key", lambda: ("test-api-key", "env"))
    monkeypatch.setattr(hark_core, "_google_request", lambda url, key, body: {"name": "tok-mika"})

    out = hark_core.create_session({"persona": "mika"})
    expected = hark_core.effective_agent_name(hark_core.load_settings(), "mika")
    assert out["agent_name"] == expected
    assert out["agent_name"] != hark_core.agent_name()


def test_write_settings_patch_concurrent_threads_preserve_keys(tmp_path, monkeypatch):
    import hark_host

    settings_file = tmp_path / "config.json"
    monkeypatch.setattr(hark_host, "_standalone_config_path", lambda: settings_file)

    errors: list[BaseException] = []

    def _worker(idx: int):
        try:
            hark_host.write_settings_patch("hark", {f"k_{idx}": idx})
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    for i in range(12):
        assert saved[f"k_{i}"] == i

