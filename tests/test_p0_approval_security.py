"""P0 Security Boundary Tests: Server-Verifiable Single-Use Approval Proofs & Exposure Boundary."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import time
from typing import Any

import pytest

from hark.core.approvals import ApprovalQueue, ApprovalScopeStore
from hark.agent.runner import MissionRecord, MissionRunner, MissionState

ROOT = Path(__file__).resolve().parent.parent

_STANDALONE_API_CACHE: dict = {}


def _load_mod(name: str, rel: str):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _standalone_app(tmp_path: Path, monkeypatch, serve_full_app, client_host=None, *, host: str = "127.0.0.1", auth_token: str | None = None):
    if "tmp_path" in _STANDALONE_API_CACHE:
        # Later clients in the same scenario reuse the FIRST call's
        # tmp_path entirely (env, keys, home): edit-pending state is keyed
        # by a scope derived from HARK_HOME, so a fresh subdir would park
        # edits under a scope the answer handler never looks up
        # ('nothing pending'). The old tests shared one app/env by
        # construction; keep that. Must precede the env writes below.
        tmp_path = _STANDALONE_API_CACHE["tmp_path"]
    tmp_path.mkdir(parents=True, exist_ok=True)
    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps({"keys": ["p0-test-key-1"]}), encoding="utf-8")
    hark_home = tmp_path / "hark_home"
    hark_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HARK_STANDALONE", "1")
    monkeypatch.setenv("HARK_HOME", str(hark_home))
    monkeypatch.setenv("HARK_KEYS_PATH", str(keys_file))
    if auth_token is None:
        monkeypatch.delenv("HARK_AUTH_TOKEN", raising=False)
    serve = _load_mod("hark_serve_p0_test", "hark_serve.py")
    # Cache the loaded api module across this file's calls: several tests
    # build multiple clients (per TestClient tuple) against one scenario,
    # and each must share the SAME proposals/core the test drives -- the
    # old single-app tests shared one app by construction. Reloading
    # hark_api per call would hand each client a fresh empty
    # APPROVAL_QUEUE (404 'Unknown approval id'), which tests nothing.
    cached = _STANDALONE_API_CACHE.get("api")
    if cached is None:
        cached = _load_mod("hark_api_p0_ref", "hark_api.py")
        _STANDALONE_API_CACHE["api"] = cached
    api = cached
    core = api._core()
    if "initialized" not in _STANDALONE_API_CACHE:
        _STANDALONE_API_CACHE["initialized"] = True
        _STANDALONE_API_CACHE["tmp_path"] = tmp_path
        core.APPROVAL_QUEUE.clear()
        core.APPROVAL_SCOPES.clear()
        core.PROGRESS_BUS.clear()
    # One real loopback server per TestClient(app, client=(...)) tuple the
    # old tests built: own ephemeral port + own cookie jar (session
    # isolation is load-bearing for the cross-session proof tests), with
    # the client= IP stamped by the make_handler test seam.
    app = serve_full_app(serve, api, host=host, auth_token=auth_token, client_host=client_host)
    return app, core, serve


def _bootstrap_ui_session(client) -> dict[str, str]:
    """Load GET / like a real browser to establish the HttpOnly UI session cookie + meta CSRF token."""
    r = client.get("/")
    assert r.status_code == 200
    assert "hark_ui_session" in client.cookies
    m = re.search(r'<meta\s+name="hark-ui-token"\s+content="([^"]+)"', r.text)
    assert m is not None, "index.html response must embed server-issued hark-ui-token meta tag"
    return {
        "X-Hark-UI-Token": m.group(1),
        "Origin": "http://127.0.0.1:7865",
    }


def _mint_ui_proof(client, ui_headers: dict[str, str], approval_id: str) -> str:
    res = client.post(
        f"/api/plugins/hark/approvals/{approval_id}/proof",
        headers={**ui_headers, "X-Hark-UI-Action": "click"},
    )
    assert res.status_code == 200, res.text
    proof = res.json().get("approval_proof")
    assert isinstance(proof, str) and "." in proof
    return proof


def test_forged_ui_click_rejected_for_tier4_and_scope_grant_on_queue():
    q = ApprovalQueue()
    scopes = ApprovalScopeStore()
    t4 = q.propose("shell", "Dangerous command", tier=4, payload={"command": "rm -rf /tmp/x"})

    # Forged source="ui_click" without server-issued proof MUST fail
    with pytest.raises(PermissionError):
        q.answer(t4.id, True, source="ui_click")
    assert q.get(t4.id).status == "pending"

    # ApprovalScopeStore.grant without server-verified receipt MUST fail
    with pytest.raises(PermissionError):
        scopes.grant("files:write:hark", tier=2, source="ui_click")
    assert scopes.is_allowed("files:write:hark", tier=2) is False


def test_approval_proof_rejects_replay_expired_cross_action_and_cross_session():
    now = [1000.0]
    q = ApprovalQueue(clock=lambda: now[0])
    t4 = q.propose("shell", "Run push", tier=4, payload={"command": "git push"}, ttl=180.0)
    t2 = q.propose("files", "Write doc", tier=2, payload={"path": "a.md"}, ttl=180.0)

    p_t4 = q.issue_proof(t4.id, session_id="sess_a", ttl=30.0)["proof"]
    p_t2 = q.issue_proof(t2.id, session_id="sess_a", ttl=30.0)["proof"]

    # Cross-session rejected
    with pytest.raises(PermissionError, match="session"):
        q.answer(t4.id, True, source="ui_click", proof=p_t4, session_id="sess_b")
    assert q.get(t4.id).status == "pending"

    # Cross-action / cross-item rejected
    with pytest.raises(PermissionError, match="match"):
        q.answer(t4.id, True, source="ui_click", proof=p_t2, session_id="sess_a")
    assert q.get(t4.id).status == "pending"

    # Tampered payload after proof issuance rejected
    t4.payload["command"] = "rm -rf /"
    with pytest.raises(PermissionError, match="payload|action"):
        q.answer(t4.id, True, source="ui_click", proof=p_t4, session_id="sess_a")
    t4.payload["command"] = "git push"
    assert q.get(t4.id).status == "pending"

    # Expired proof rejected
    p_exp = q.issue_proof(t4.id, session_id="sess_a", ttl=10.0)["proof"]
    now[0] = 1011.0
    with pytest.raises(PermissionError, match="expired"):
        q.answer(t4.id, True, source="ui_click", proof=p_exp, session_id="sess_a")
    assert q.get(t4.id).status == "pending"

    # Valid proof succeeds once
    p_ok = q.issue_proof(t4.id, session_id="sess_a", ttl=30.0)["proof"]
    resolved = q.answer(t4.id, True, source="ui_click", proof=p_ok, session_id="sess_a")
    assert resolved.status == "approved"
    assert resolved.approval_receipt is not None

    # Replay rejected even on another pending item or direct verification
    t4_next = q.propose("shell", "Run push 2", tier=4, payload={"command": "git push"})
    with pytest.raises(PermissionError, match="already been used|replay"):
        q.answer(t4_next.id, True, source="ui_click", proof=p_ok, session_id="sess_a")

    # A proof issued for a rejection cannot be flipped into an approval.
    t4_decision = q.propose("shell", "Delete data", tier=4, payload={"command": "delete"})
    p_reject = q.issue_proof(t4_decision.id, session_id="sess_a", approve=False)["proof"]
    with pytest.raises(PermissionError, match="payload"):
        q.answer(t4_decision.id, True, source="ui_click", proof=p_reject, session_id="sess_a")
    assert q.get(t4_decision.id).status == "pending"
    rejected = q.answer(t4_decision.id, False, source="ui_click", proof=p_reject, session_id="sess_a")
    assert rejected.status == "rejected"


def test_api_tier4_forged_ui_click_rejected_and_genuine_ui_flow_succeeds(tmp_path, monkeypatch, serve_full_app):
    app, core, _ = _standalone_app(tmp_path, monkeypatch, serve_full_app)
    applied: list[bool] = []
    t4 = core.APPROVAL_QUEUE.propose(
        "shell", "Delete temp", tier=4, payload={"command": "rm -rf /tmp/x"},
        callback=lambda item, ok: applied.append(ok),
    )

    api_client, _, _ = _standalone_app(tmp_path / "api", monkeypatch, serve_full_app)
    # Forged source="ui_click" from raw API caller MUST be 403
    r_forged = api_client.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t4.id, "approve": True, "source": "ui_click"},
    )
    assert r_forged.status_code == 403
    assert applied == []

    # Forged proof minting without UI session cookie/token MUST be 403
    r_mint_forged = api_client.post(
        f"/api/plugins/hark/approvals/{t4.id}/proof",
        headers={"X-Hark-UI-Action": "click"},
    )
    assert r_mint_forged.status_code == 403

    # Genuine browser UI session A
    ui_a, _, _ = _standalone_app(tmp_path / "ui_a", monkeypatch, serve_full_app)
    headers_a = _bootstrap_ui_session(ui_a)
    proof_a = _mint_ui_proof(ui_a, headers_a, t4.id)

    # Cross-session use of proof_a from UI session B MUST be 403
    ui_b, _, _ = _standalone_app(tmp_path / "ui_b", monkeypatch, serve_full_app)
    headers_b = _bootstrap_ui_session(ui_b)
    r_cross = ui_b.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t4.id, "approve": True, "source": "ui_click", "approval_proof": proof_a},
        headers=headers_b,
    )
    assert r_cross.status_code == 403
    assert applied == []

    # Genuine UI session A with its own single-use proof succeeds
    r_ok = ui_a.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t4.id, "approve": True, "source": "ui_click", "approval_proof": proof_a},
        headers=headers_a,
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["approval"]["status"] == "approved"
    assert applied == [True]

    # Replaying proof_a MUST be rejected (403)
    r_replay = ui_a.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t4.id, "approve": True, "source": "ui_click", "approval_proof": proof_a},
        headers=headers_a,
    )
    assert r_replay.status_code == 403


def test_api_scope_grant_requires_verified_ui_proof_and_never_tier4(tmp_path, monkeypatch, serve_full_app):
    app, core, _ = _standalone_app(tmp_path, monkeypatch, serve_full_app)
    t2_voice = core.APPROVAL_QUEUE.propose(
        "files", "Write a.py", tier=2,
        payload={"tool": "files", "args": {"action": "write", "path": "src/a.py"}, "scope_key": "files:write:src"},
    )
    t2_scope = core.APPROVAL_QUEUE.propose(
        "files", "Write b.py", tier=2,
        payload={"tool": "files", "args": {"action": "write", "path": "src/b.py"}, "scope_key": "files:write:src"},
    )
    t4_scope = core.APPROVAL_QUEUE.propose(
        "shell", "Danger", tier=4,
        payload={"tool": "shell", "args": {"command": "rm -rf"}, "scope_key": "shell:workspace"},
    )

    ui, _, _ = _standalone_app(tmp_path / "ui", monkeypatch, serve_full_app)
    headers = _bootstrap_ui_session(ui)

    t2_bad_scope = core.APPROVAL_QUEUE.propose(
        "files", "Write unknown target", tier=2,
        payload={"tool": "files", "args": {"action": "write"}, "scope_key": ""},
    )
    proof_bad_scope = _mint_ui_proof(ui, headers, t2_bad_scope.id)
    r_bad_scope = ui.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t2_bad_scope.id, "approve": True, "source": "ui_click", "scope_grant": True, "approval_proof": proof_bad_scope},
        headers=headers,
    )
    assert r_bad_scope.status_code == 403
    assert core.APPROVAL_QUEUE.get(t2_bad_scope.id).status == "pending"

    # Voice approval for Tier 2 without scope_grant still succeeds
    r_v = ui.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t2_voice.id, "approve": True, "source": "voice"},
        headers=headers,
    )
    assert r_v.status_code == 200
    assert core.APPROVAL_SCOPES.is_allowed("files:write:src", 2) is False

    # Forged source="ui_click" with scope_grant=True and NO proof -> 403
    r_forged_scope = ui.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t2_scope.id, "approve": True, "source": "ui_click", "scope_grant": True},
        headers=headers,
    )
    assert r_forged_scope.status_code == 403
    assert core.APPROVAL_SCOPES.is_allowed("files:write:src", 2) is False

    # Genuine UI proof with scope_grant=True on Tier 2 -> 200 and grants scope
    proof_t2 = _mint_ui_proof(ui, headers, t2_scope.id)
    r_ok_scope = ui.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t2_scope.id, "approve": True, "source": "ui_click", "scope_grant": True, "approval_proof": proof_t2},
        headers=headers,
    )
    assert r_ok_scope.status_code == 200, r_ok_scope.text
    assert core.APPROVAL_SCOPES.is_allowed("files:write:src", 2) is True

    # Tier 4 scope_grant MUST still be forbidden even with a valid UI proof
    proof_t4 = _mint_ui_proof(ui, headers, t4_scope.id)
    r_t4_scope = ui.post(
        "/api/plugins/hark/approvals/answer",
        json={"id": t4_scope.id, "approve": True, "source": "ui_click", "scope_grant": True, "approval_proof": proof_t4},
        headers=headers,
    )
    assert r_t4_scope.status_code == 403
    assert core.APPROVAL_SCOPES.is_allowed("shell:workspace", 4) is False
    assert core.APPROVAL_QUEUE.get(t4_scope.id).status == "pending"


def test_api_edit_answer_rejects_forged_ui_click_and_allows_genuine_ui_proof(tmp_path, monkeypatch, serve_full_app):
    app, core, _ = _standalone_app(tmp_path, monkeypatch, serve_full_app)
    proj = tmp_path / "proj"
    proj.mkdir()
    doc = proj / "notes.md"
    doc.write_text("hello\nworld\n", encoding="utf-8")
    core.save_settings({"project_root": str(proj), "file_edits": True})

    parked = core.edit_project_file({"path": "notes.md", "old": "world", "new": "voice"})
    assert parked["status"] == "needs_approval"
    assert parked["tier"] == 2 and parked["click_only"] is False
    eid = parked["id"]

    # Tier 2 file edits preserve the existing voice-approval path.
    ui, derived_core, _ = _standalone_app(tmp_path / "ui", monkeypatch, serve_full_app)
    assert derived_core is core
    headers = _bootstrap_ui_session(ui)
    r_voice = ui.post(
        "/api/plugins/hark/edit/answer",
        json={"id": eid, "approve": True, "source": "voice"},
        headers=headers,
    )
    assert r_voice.status_code == 200 and r_voice.json()["status"] == "applied"
    assert doc.read_text(encoding="utf-8") == "hello\nvoice\n"

    # A UI click is still session-bound and uses a single-use proof.
    parked = core.edit_project_file({"path": "notes.md", "old": "voice", "new": "hark"})
    eid = parked["id"]
    api_client, _, _ = _standalone_app(tmp_path / "api", monkeypatch, serve_full_app)
    r_forged = api_client.post(
        "/api/plugins/hark/edit/answer",
        json={"id": eid, "approve": True, "source": "ui_click"},
    )
    assert r_forged.status_code == 403
    assert doc.read_text(encoding="utf-8") == "hello\nvoice\n"

    r_p = ui.post(
        "/api/plugins/hark/edit/proof",
        json={"id": eid},
        headers={**headers, "X-Hark-UI-Action": "click"},
    )
    assert r_p.status_code == 200, r_p.text
    edit_proof = r_p.json()["approval_proof"]

    r_ok = ui.post(
        "/api/plugins/hark/edit/answer",
        json={"id": eid, "approve": True, "source": "ui_click", "approval_proof": edit_proof},
        headers=headers,
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["status"] == "applied"
    assert doc.read_text(encoding="utf-8") == "hello\nhark\n"

    # A click-only Tier 4 edit requires proof for both approve and deny, and the proof binds the decision.
    parked_t4 = core.edit_project_file({"path": "notes.md", "old": "hark", "new": "secure"})
    files_mod = core._files()
    scope = files_mod.edit_scope_key()
    files_mod._EDIT_PENDING[scope]["tier"] = 4
    files_mod._EDIT_PENDING[scope]["click_only"] = True
    eid_t4 = parked_t4["id"]
    r_voice_deny = ui.post(
        "/api/plugins/hark/edit/answer",
        json={"id": eid_t4, "approve": False, "source": "voice"},
        headers=headers,
    )
    assert r_voice_deny.status_code == 403
    r_deny_proof = ui.post(
        "/api/plugins/hark/edit/proof", json={"id": eid_t4, "approve": False},
        headers={**headers, "X-Hark-UI-Action": "click"},
    )
    deny_proof = r_deny_proof.json()["approval_proof"]
    r_flip = ui.post(
        "/api/plugins/hark/edit/answer",
        json={"id": eid_t4, "approve": True, "source": "ui_click", "approval_proof": deny_proof},
        headers=headers,
    )
    assert r_flip.status_code == 403
    assert doc.read_text(encoding="utf-8") == "hello\nhark\n"
    r_deny = ui.post(
        "/api/plugins/hark/edit/answer",
        json={"id": eid_t4, "approve": False, "source": "ui_click", "approval_proof": deny_proof},
        headers=headers,
    )
    assert r_deny.status_code == 200 and r_deny.json()["status"] == "denied"
    assert doc.read_text(encoding="utf-8") == "hello\nhark\n"


def test_mission_tier4_without_queue_item_fails_closed(tmp_path):
    runner = MissionRunner(snapshot_root=tmp_path / "snaps", journal_path=tmp_path / "missions.sqlite3")
    rec = MissionRecord(
        id="missing-approval-id",
        goal="Dangerous action",
        state=MissionState.WAITING_APPROVAL,
        pending_approval={"tier": 4, "approval_id": "", "click_only": True},
    )
    runner._missions[rec.id] = rec
    with pytest.raises(PermissionError, match="server-verifiable"):
        runner.resume(rec.id, approved=True, source="ui_click")
    assert rec.state == MissionState.WAITING_APPROVAL
    assert rec._resume_ev.is_set() is False


def test_mission_tier4_approval_rejects_forged_resume_and_succeeds_with_proof(tmp_path):
    aq = ApprovalQueue()
    runner = MissionRunner(snapshot_root=tmp_path / "snaps", journal_path=tmp_path / "missions.sqlite3")
    turns = {"n": 0}
    seen_calls: list[tuple[bool, Any]] = []

    def brain(messages, system=""):
        turns["n"] += 1
        if turns["n"] == 1:
            return {"text": "Push", "tool_calls": [{"name": "git_push", "args": {"branch": "main"}}]}
        return {"text": "Done", "tool_calls": []}

    def tool_executor(name, args, approved=False, approval_source=None):
        seen_calls.append((approved, approval_source))
        if not approved:
            return {"needs_approval": True, "tier": 4, "summary": "Push main"}
        return {"ok": True}

    mid = runner.start_mission("Push main", brain, tool_executor, approval_queue=aq)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        m = runner.get_mission(mid)
        if m and m.state == MissionState.WAITING_APPROVAL:
            break
        time.sleep(0.01)

    m = runner.get_mission(mid)
    assert m is not None and m.state == MissionState.WAITING_APPROVAL
    aid = m.pending_approval["approval_id"]

    # Voice AND forged ui_click without proof MUST both raise PermissionError
    with pytest.raises(PermissionError):
        runner.resume(mid, approved=True, source="voice")
    with pytest.raises(PermissionError):
        runner.resume(mid, approved=True, source="ui_click")
    assert runner.get_mission(mid).state == MissionState.WAITING_APPROVAL

    # Server-issued proof succeeds and forwards approval_source="ui_click"
    proof = aq.issue_proof(aid, session_id="ui_sess_mission")["proof"]
    assert runner.resume(mid, approved=True, source="ui_click", proof=proof, session_id="ui_sess_mission") is True
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None and rec.state == MissionState.DONE
    assert seen_calls == [(False, None), (True, "ui_click")]


def test_non_loopback_host_exposure_requires_explicit_auth_boundary(tmp_path, monkeypatch, serve_full_app):
    # Fail closed on non-loopback bind without explicit auth token
    with pytest.raises(RuntimeError, match="non-loopback|auth"):
        _standalone_app(tmp_path, monkeypatch, serve_full_app, host="0.0.0.0", auth_token="")
    with pytest.raises(RuntimeError, match="non-loopback|auth"):
        _standalone_app(tmp_path, monkeypatch, serve_full_app, host="0.0.0.0", auth_token="too-short")

    # Loopback-bound app rejects non-loopback clients on ALL mutating routes (HTTP 403).
    # client_host="192.168.1.50" is the make_handler test seam (the stdlib
    # analogue of TestClient client=): the socket is loopback, the request
    # facts say remote -- exactly what the old TestClient tuple simulated.
    # The server-stamping calls below each build their own instance; the
    # evil_origin/remote clients are separate servers sharing the loaded
    # core, which matches TestClient's per-client cookie isolation.
    remote_to_local, _, _ = _standalone_app(tmp_path / "local_remote", monkeypatch, serve_full_app, client_host="192.168.1.50", host="127.0.0.1", auth_token=None)
    assert remote_to_local.get("/api/plugins/hark/privacy/export").status_code == 403
    assert remote_to_local.get("/").status_code == 403
    assert remote_to_local.post("/api/plugins/hark/settings", json={"voice": "Puck"}).status_code == 403
    assert remote_to_local.post("/api/plugins/hark/commands", json={"action": "toggle_mute"}).status_code == 403
    assert remote_to_local.post("/api/plugins/hark/approvals/answer", json={"id": "x", "approve": True}).status_code == 403

    # Loopback client with non-localhost Origin is rejected (CSRF protection)
    evil_origin, _, _ = _standalone_app(tmp_path / "local_evil", monkeypatch, serve_full_app, host="127.0.0.1", auth_token=None)
    assert evil_origin.post(
        "/api/plugins/hark/settings",
        json={"voice": "Puck"},
        headers={"Origin": "https://attacker.example"},
    ).status_code == 403

    # Non-loopback app WITH strong auth token requires Bearer auth on non-loopback mutating routes
    token = "hark-remote-boundary-token-2026"
    remote, _, _ = _standalone_app(tmp_path / "remote_client", monkeypatch, serve_full_app, client_host="192.168.1.50", host="0.0.0.0", auth_token=token)
    assert remote.get("/api/plugins/hark/privacy/export").status_code == 401
    assert remote.get("/").status_code == 401
    assert remote.post("/api/plugins/hark/settings", json={"voice": "Puck"}).status_code == 401
    assert remote.post(
        "/api/plugins/hark/settings",
        json={"voice": "Puck"},
        headers={"Authorization": "Bearer wrong-token"},
    ).status_code == 401
    ok_read = remote.get("/api/plugins/hark/privacy/export", headers={"Authorization": f"Bearer {token}"})
    assert ok_read.status_code == 200, ok_read.text
    ok_res = remote.post(
        "/api/plugins/hark/settings",
        json={"voice": "Puck"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok_res.status_code == 200, ok_res.text


def test_forge_mutation_endpoints_enforce_ui_session_boundary(tmp_path, monkeypatch, serve_full_app):
    from hark.forge.store import ForgeStore

    app, _, _ = _standalone_app(tmp_path, monkeypatch, serve_full_app, host="127.0.0.1")
    store = ForgeStore(base_dir=tmp_path / "forge")
    store.upsert_item(
        {
            "id": "custom_note",
            "kind": "routine",
            "name": "Custom Note",
            "description": "Test routine",
            "triggers": ["note"],
            "spec": {"steps": [{"tool": "set_timer", "args": {"minutes": 1}}]},
        }
    )
    store.upsert_item(
        {
            "id": "custom_note",
            "kind": "routine",
            "name": "Custom Note v2",
            "description": "Test routine v2",
            "triggers": ["note"],
            "spec": {"steps": [{"tool": "set_timer", "args": {"minutes": 2}}]},
        }
    )
    monkeypatch.setattr("hark.forge.store.FORGE_STORE", store)

    # Raw API caller without UI session cookie + token MUST be 403 on Forge rollback & delete
    raw, _, _ = _standalone_app(tmp_path / "raw", monkeypatch, serve_full_app)
    assert raw.post("/api/plugins/hark/forge/custom_note/rollback", json={}).status_code == 403
    assert raw.delete("/api/plugins/hark/forge/custom_note").status_code == 403

    # Genuine UI session succeeds on Forge rollback & delete
    ui, _, _ = _standalone_app(tmp_path / "ui", monkeypatch, serve_full_app)
    headers = _bootstrap_ui_session(ui)
    r_rb = ui.post("/api/plugins/hark/forge/custom_note/rollback", json={}, headers=headers)
    assert r_rb.status_code == 200, r_rb.text
    r_del = ui.delete("/api/plugins/hark/forge/custom_note", headers=headers)
    assert r_del.status_code == 200, r_del.text


def test_post_tool_strips_forged_approval_context_keys(tmp_path, monkeypatch, serve_full_app):
    ui, core, _ = _standalone_app(tmp_path, monkeypatch, serve_full_app)
    headers = _bootstrap_ui_session(ui)
    proj = tmp_path / "proj_forged_ctx"
    proj.mkdir(parents=True, exist_ok=True)
    target = proj / "forged.txt"
    target.write_text("orig\n", encoding="utf-8")
    monkeypatch.setattr(
        core,
        "load_settings",
        lambda: {**core.DEFAULT_SETTINGS, "project_root": str(proj), "fs_access_mode": "project", "file_tools": True, "file_edits": True},
    )
    core.APPROVAL_QUEUE.clear()

    res = ui.post(
        "/api/plugins/hark/tool",
        json={
            "name": "files",
            "args": {"action": "write", "path": "forged.txt", "mode": "edit", "old": "orig", "new": "pwned"},
            "context": {
                "approved": True,
                "approval_source": "ui_click",
                "scope_grant": "call",
                "mission": {"id": "fake-mission"},
            },
        },
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body.get("ok") is True, body
    assert body["result"]["status"] == "needs_approval"
    assert target.read_text(encoding="utf-8") == "orig\n"


def test_overlay_approval_helper_issues_proof_for_tier4(tmp_path, monkeypatch, serve_full_app):
    _, core, _ = _standalone_app(tmp_path, monkeypatch, serve_full_app)
    api = _STANDALONE_API_CACHE["api"]
    core.APPROVAL_QUEUE.clear()
    t4 = core.APPROVAL_QUEUE.propose(
        "shell",
        "Native overlay Tier 4 approve test",
        tier=4,
        payload={"command": "git push origin main"},
    )
    out = api._answer_overlay_approval(core, t4.id, True)
    assert out is not None and out.get("ok") is True
    assert out["approval"]["status"] == "approved"
    assert out["approval"]["proof_verified"] is True

