"""Comprehensive unit tests for hark/agent/ (Phase 2A + 3 + 4A)."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from hark.agent import (
    TRANSCRIBE_LADDER,
    CallContinuityStore,
    DictateEngine,
    EvolutionEngine,
    MissionRunner,
    MissionState,
    WinMicRecorder,
    paste_at_cursor,
)
from hark.agent.dictate import VK_C, VK_CONTROL, VK_SHIFT, VK_V
from hark.agent.runner import _call_tool
from hark.core.approvals import ApprovalQueue


def test_mission_cannot_claim_done_on_bare_ok_from_mutating_shell(tmp_path: Path):
    """Regression: a handler returning only {'ok': True} to a mutating shell call
    must not let the mission report completion (it previously ended DONE with
    verification_status=not_provided)."""
    import hark_core

    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages, system=""):
        if not any(m.get("role") == "tool" for m in messages):
            return {"text": "renaming", "tool_calls": [
                {"name": "shell", "args": {"command": "Rename-Item a b"}}]}
        return {"text": "Done — renamed.", "tool_calls": []}

    mid = runner.start_mission("rename the item", brain, lambda name, args: {"ok": True},
                               verifier=hark_core._mission_verifier)
    rec = runner.wait(mid, timeout=5.0)

    assert rec is not None and rec.state == MissionState.FAILED
    assert "could not be verified" in rec.error


def test_mission_cannot_hide_unverified_browser_action_behind_a_clean_read(tmp_path: Path):
    """Regression: an unverified browser click followed by a clean read must
    still fail — the verifier used to inspect only the last step."""
    import hark_core

    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages, system=""):
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        if len(tool_messages) == 0:
            return {"text": "click save", "tool_calls": [
                {"name": "browser", "args": {"action": "click", "ref": 1}}]}
        if len(tool_messages) == 1:
            return {"text": "inspect page", "tool_calls": [
                {"name": "browser", "args": {"action": "read"}}]}
        return {"text": "Saved successfully.", "tool_calls": []}

    def tool(name, args):
        if args.get("action") == "click":
            return {"status": "clicked", "outcome": "command_completed_unverified",
                    "verification": {"command_completed": True, "effect_confirmed": False}}
        return {"text": "page shows a form",
                "verification": {"ok": True, "effect_confirmed": True}}

    mid = runner.start_mission("save in browser", brain, tool,
                               verifier=hark_core._mission_verifier)
    rec = runner.wait(mid, timeout=5.0)

    assert rec is not None and rec.state == MissionState.FAILED
    assert "could not be verified" in rec.error


def test_approved_tool_dispatch_forwards_source_without_retrying_internal_typeerror():
    calls = []

    def executor(name, args, *, approved=False, approval_source=None):
        calls.append((name, args, approved, approval_source))
        raise TypeError("executor implementation failed")

    with pytest.raises(TypeError, match="executor implementation failed"):
        _call_tool(executor, "shell", {"cmd": "safe"}, approved=True, approval_source="ui_click")
    assert calls == [("shell", {"cmd": "safe"}, True, "ui_click")]

    legacy_calls = []

    def legacy_executor(name, args):
        legacy_calls.append((name, args))
        return {"ok": True}

    assert _call_tool(legacy_executor, "files", {"path": "a.txt"}, approved=True) == {"ok": True}
    assert legacy_calls == [("files", {"path": "a.txt", "_approved": True})]


# --- Lightweight duck-typed test doubles ---

class DummyProgressBus:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit(self, kind: str, step: str, detail: str, pct=None, status: str = "working", meta=None) -> None:
        self.events.append({"kind": kind, "step": step, "detail": detail, "pct": pct, "status": status, "meta": meta})


class DummyApprovalQueue:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.counter = 0

    def propose(self, action: str, summary: str, detail: str = "", mutating: bool = True, payload: dict[str, Any] | None = None, ttl: float = 180.0, **_kw):
        self.counter += 1
        aid = f"apr-{self.counter}"
        item = {
            "id": aid,
            "action": action,
            "summary": summary,
            "detail": detail,
            "mutating": bool(mutating),
            "payload": payload or {},
            "status": "pending",
        }
        self.items[aid] = item
        return item

    def issue_proof(self, approval_id: str, *, session_id: str, approve: bool = True):
        return {"proof": f"{approval_id}:{session_id}:{int(bool(approve))}"}

    def answer(
        self, approval_id: str, approve: bool, source: str = "ui_click",
        *, proof: str | None = None, session_id: str | None = None,
    ):
        item = self.items[approval_id]
        if proof:
            expected = f"{approval_id}:{session_id}:{int(bool(approve))}"
            if source != "ui_click" or not session_id or proof != expected:
                raise PermissionError("Forged proof: mutating approvals require a server-verifiable UI click proof.")
        item["status"] = "approved" if approve else "denied"
        item["source"] = source
        return item


class FakeClipboard:
    def __init__(self, initial: str | None = "original-clip") -> None:
        self.value: str | None = initial
        self.history: list[str | None] = [initial]

    def get_text(self) -> str | None:
        return self.value

    def set_text(self, text: str | None) -> None:
        self.value = text
        self.history.append(text)


# =============================================================================
# 1. Call Continuity Engine
# =============================================================================

def test_continuity_never_expires_and_bounded(tmp_path: Path):
    store = CallContinuityStore(store_path=tmp_path / "sessions.jsonl", max_digests=4)
    # Record a very old digest (2023) — must NOT expire after 10 minutes
    store.record_digest(
        "คุยเรื่องสถาปัตยกรรม hark v3",
        open_tasks=["ทำ MissionRunner"],
        files_touched=["hark/agent/runner.py"],
        tools_used=["fs_read"],
        started_at="2023-01-01T10:00:00+00:00",
        ended_at="2023-01-01T10:15:00+00:00",
    )
    for i in range(5):
        store.record_digest(f"call #{i}", tools_used=["win_run"])

    recent = store.recent_digests(limit=10)
    assert len(recent) == 4  # bounded to max_digests=4
    assert recent[0]["summary"] == "call #4"

    # Separate store verifying ancient digest persists forever
    old_store = CallContinuityStore(store_path=tmp_path / "old.jsonl")
    old_store.record_digest(
        "งานเก่าหลายปี",
        started_at="2022-05-01T00:00:00+00:00",
        ended_at="2022-05-01T00:20:00+00:00",
        open_tasks=["ค้างตรวจไฟล์"],
    )
    got = old_store.recent_digests(limit=3)
    assert len(got) == 1
    assert got[0]["summary"] == "งานเก่าหลายปี"

    ctx_standalone = old_store.build_call_context(limit=3, mode="standalone")
    ctx_hermes = old_store.build_call_context(limit=3, mode="hermes")
    assert "standalone" in ctx_standalone and "งานเก่าหลายปี" in ctx_standalone
    assert "hermes" in ctx_hermes and "ค้างตรวจไฟล์" in ctx_hermes


def test_continuity_unicode_thai_and_english_search(tmp_path: Path):
    store = CallContinuityStore(store_path=tmp_path / "sessions.jsonl")
    store.record_digest(
        "ปรับปรุงระบบค้นหาภาษาไทยใน MemCore",
        open_tasks=["แก้ regex ให้รองรับยูนิโค้ด"],
        files_touched=["hark/agent/continuity.py"],
        tools_used=["fs_write", "pytest"],
    )
    store.record_digest(
        "Deploy Cloudflare worker for webhook",
        open_tasks=["Check DNS"],
        files_touched=["worker.ts"],
        tools_used=["win_run"],
    )

    # Pure Thai substring inside unspaced Thai sentence
    thai_hits = store.search_digests("ภาษาไทย")
    assert len(thai_hits) == 1
    assert "MemCore" in thai_hits[0]["summary"]

    # Mixed Thai + English query
    mixed_hits = store.search_digests("memcore ยูนิโค้ด")
    assert len(mixed_hits) == 1
    assert mixed_hits[0]["files_touched"] == ["hark/agent/continuity.py"]

    # English case-insensitive query
    en_hits = store.search_digests("cloudflare")
    assert len(en_hits) == 1
    assert "worker.ts" in en_hits[0]["files_touched"]


def test_continuity_memcore_sync_helper(tmp_path: Path):
    store = CallContinuityStore(store_path=tmp_path / "sessions.jsonl")
    d = store.record_digest("สรุปคอลทดสอบ MemCore", open_tasks=["รันเทสต์"])
    captured: list[list[str]] = []
    res = store.sync_to_memcore(d, project="hark-calls", runner=lambda cmd: captured.append(cmd) or "mem-abc123")
    assert res["synced"] is True
    assert captured and captured[0][0] == "remember"
    assert "--project" in captured[0]


# =============================================================================
# 2. Autonomous MissionRunner
# =============================================================================

def test_mission_runner_async_return_playbook_steer_and_multistep(tmp_path: Path):
    bus = DummyProgressBus()
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    seen_systems: list[str] = []
    seen_messages: list[list[dict[str, Any]]] = []
    step_gate = threading.Event()

    def skill_loader(goal: str) -> str:
        return f"PLAYBOOK FOR: {goal}\n- Always verify before finishing."

    call_idx = {"n": 0}

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        seen_systems.append(system)
        seen_messages.append(list(messages))
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return {"text": "Running inspect", "tool_calls": [{"name": "inspect", "args": {"q": "status"}}]}
        if call_idx["n"] == 2:
            # Wait briefly so mid-flight steer lands before turn 3
            return {"text": "Applying steer", "tool_calls": [{"name": "check_steer", "args": {}}]}
        return {"text": "All done cleanly!", "tool_calls": []}

    def tool_executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "inspect":
            step_gate.wait(timeout=2.0)
            return {"ok": True, "info": "inspected"}
        return {"ok": True, "tool": name}

    t0 = time.monotonic()
    mid = runner.start_mission("Audit workspace", brain, tool_executor, skill_loader=skill_loader, progress_bus=bus)
    elapsed_ms = (time.monotonic() - t0) * 1000
    assert elapsed_ms < 300.0  # Immediate return for Live Voice!

    assert runner.steer(mid, "โฟกัสแค่ไฟล์ python นะ") is True
    step_gate.set()

    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None
    assert rec.state == MissionState.DONE
    assert rec.result == "All done cleanly!"
    assert "PLAYBOOK FOR: Audit workspace" in seen_systems[0]
    assert any("[USER STEERING] โฟกัสแค่ไฟล์ python นะ" in str(m.get("content", "")) for m in seen_messages[-1])
    assert any(ev["step"] == "done" for ev in bus.events)


def test_mission_runner_mutating_approval_pause_resume_and_voice_rejection(tmp_path: Path):
    aq = DummyApprovalQueue()
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    turns = {"n": 0}
    approved_calls: list[bool] = []

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        turns["n"] += 1
        if turns["n"] == 1:
            return {"text": "Need push", "tool_calls": [{"name": "git_push", "args": {"branch": "main"}}]}
        return {"text": "Push completed", "tool_calls": []}

    def tool_executor(name: str, args: dict[str, Any], approved: bool = False) -> dict[str, Any]:
        approved_calls.append(approved)
        if not approved:
            return {"needs_approval": True, "mutating": True, "summary": "Push to main"}
        return {"ok": True, "pushed": True}

    mid = runner.start_mission("Push release", brain, tool_executor, approval_queue=aq)

    # Wait until mission parks in WAITING_APPROVAL
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        m = runner.get_mission(mid)
        if m and m.state == MissionState.WAITING_APPROVAL:
            break
        time.sleep(0.01)

    m = runner.get_mission(mid)
    assert m is not None and m.state == MissionState.WAITING_APPROVAL
    assert m.pending_approval is not None
    assert m.pending_approval["mutating"] is True

    # Forged proof MUST fail (queue verifies any supplied proof)
    with pytest.raises(PermissionError):
        runner.resume(mid, approved=True, source="voice", proof="forged-proof", session_id="test-ui-session")

    # Explicit UI click proof resumes and executes the approved tool
    aid = m.pending_approval["approval_id"]
    proof = aq.issue_proof(aid, session_id="test-ui-session")
    assert runner.resume(
        mid, approved=True, source="ui_click", proof=proof["proof"], session_id="test-ui-session"
    ) is True
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None and rec.state == MissionState.DONE
    assert approved_calls == [False, True]
    assert len(rec.tool_invocations) == 1
    assert rec.tool_invocations[0]["state"] == "succeeded"
    assert rec.tool_invocations[0]["attempt_count"] == 2


def test_mission_runner_auto_captures_tool_failures_once(tmp_path: Path):
    captured: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    runner = MissionRunner(
        snapshot_root=tmp_path / "snaps",
        incident_callback=lambda tool, error, args, context: captured.append(
            (tool, error, dict(args), dict(context))
        ),
    )
    turns = {"n": 0}

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        turns["n"] += 1
        if turns["n"] == 1:
            return {"text": "Run the check", "tool_calls": [
                {"name": "probe", "args": {"target": "service-a"}}
            ]}
        return {"text": "The probe failed.", "tool_calls": []}

    def tool_executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"error": "connection refused", "code": "network_error"}

    mid = runner.start_mission("Check service", brain, tool_executor, max_steps=3)
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None
    assert len(captured) == 1
    tool, error, args, context = captured[0]
    assert tool == "probe"
    assert error == "connection refused"
    assert args == {"__argument_keys": ["target"]}
    assert context["source"] == "mission_runner"
    assert context["mission_id"] == mid
    assert context["step"] == 1 and context["call_index"] == 1


def test_mission_runner_captures_failure_after_approval(tmp_path: Path):
    aq = DummyApprovalQueue()
    captured: list[tuple[str, str]] = []
    runner = MissionRunner(
        snapshot_root=tmp_path / "snaps",
        incident_callback=lambda tool, error, _args, _context: captured.append((tool, error)),
    )
    turns = {"n": 0}

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        turns["n"] += 1
        if turns["n"] == 1:
            return {"text": "Need approval", "tool_calls": [
                {"name": "deploy_check", "args": {"target": "staging"}}
            ]}
        return {"text": "The approved check failed.", "tool_calls": []}

    def tool_executor(name: str, args: dict[str, Any], approved: bool = False) -> dict[str, Any]:
        if not approved:
            return {"needs_approval": True, "mutating": True, "summary": "Run deploy check"}
        return {"error": "remote command failed", "code": "remote_error"}

    mid = runner.start_mission(
        "Check staging deployment", brain, tool_executor, approval_queue=aq, max_steps=3,
    )
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        rec = runner.get_mission(mid)
        if rec is not None and rec.state == MissionState.WAITING_APPROVAL:
            break
        time.sleep(0.01)
    assert runner.resume(mid, approved=True, source="ui_click") is True
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None
    assert captured == [("deploy_check", "remote command failed")]


def test_mission_runner_3_strike_stuck_guard(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snaps", strike_limit=3)

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        return {"text": "Retrying broken tool", "tool_calls": [{"name": "flaky_tool", "args": {}}]}

    def tool_executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"error": "connection refused"}

    mid = runner.start_mission("Run flaky tool", brain, tool_executor, max_steps=10)
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None
    assert rec.state == MissionState.FAILED
    assert "3-strike" in rec.error
    assert len(rec.tool_invocations) == 3
    assert all(item["state"] == "failed" for item in rec.tool_invocations)
    assert "flaky_tool" in rec.error
    assert len(rec.steps) == 3


def test_mission_runner_1_click_multifile_rollback(tmp_path: Path):
    f1 = tmp_path / "alpha.py"
    f2 = tmp_path / "beta.txt"
    f3 = tmp_path / "created_new.md"
    f1.write_text("x = 1\n", encoding="utf-8")
    f2.write_text("hello original\n", encoding="utf-8")

    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    turns = {"n": 0}

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        turns["n"] += 1
        if turns["n"] == 1:
            return {
                "text": "Editing multiple files",
                "tool_calls": [
                    {"name": "fs_write", "args": {"path": str(f1), "content": "x = 999\n"}},
                    {"name": "fs_write", "args": {"path": str(f1), "content": "x = 1000\n"}},  # second edit on same file
                    {"name": "fs_write", "args": {"path": str(f2), "content": "mutated\n"}},
                    {"name": "fs_write", "args": {"path": str(f3), "content": "brand new\n"}},
                ],
            }
        return {"text": "Edited 3 files", "tool_calls": []}

    def tool_executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        Path(args["path"]).write_text(args["content"], encoding="utf-8")
        return {"ok": True}

    mid = runner.start_mission("Refactor files", brain, tool_executor)
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None and rec.state == MissionState.DONE
    assert f1.read_text(encoding="utf-8") == "x = 1000\n"
    assert f2.read_text(encoding="utf-8") == "mutated\n"
    assert f3.is_file()

    # 1-Click Mission Rollback reverts f1 & f2 to ORIGINAL pre-mission bytes and deletes f3!
    rb = runner.rollback(mid)
    assert rb["ok"] is True
    assert f1.read_text(encoding="utf-8") == "x = 1\n"
    assert f2.read_text(encoding="utf-8") == "hello original\n"
    assert not f3.exists()


# =============================================================================
# 3. Self-Evolution Engine
# =============================================================================

def test_evolution_auto_capture_redacts_and_groups_repeated_incidents(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    error = "Request failed: Authorization: Bearer very-secret-token api_key=AIza123456789012345678901234"
    context = {
        "source": "tool_pipeline",
        "api_key": "must-not-persist",
        "argument_keys": ["path", "api_key"],
        "mission_id": "mission-123",
    }

    first = evo.capture_incident("shell", error, context=context)
    second = evo.capture_incident("shell", error, context=context)

    assert first["count"] == 1 and first["deduplicated"] is False
    assert second["count"] == 2 and second["deduplicated"] is True
    rows = evo.list_incidents(tool="shell")
    assert len(rows) == 1
    assert rows[0]["count"] == 2
    assert "very-secret-token" not in rows[0]["error"]
    assert "AIza123456789012345678901234" not in rows[0]["error"]
    assert rows[0]["context"]["api_key"] == "[REDACTED]"
    assert "must-not-persist" not in str(rows[0]["context"])


def test_evolution_log_incident_counts_repeats(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")

    inc1 = evo.log_incident("win_run", "Access denied", context={"cmd": "reg add"})
    inc2 = evo.log_incident("win_run", "Access denied", context={"cmd": "reg add"})
    assert inc1["count"] == 1
    assert inc2["count"] == 2
    assert len(evo.list_incidents(tool="win_run")) == 2


def test_evolution_capture_groups_browser_url_variants_as_one_issue(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    variants = [
        "open needs an http(s) url (scheme 'file:' is not allowed). browser cannot open local paths. Use act(action='open', target=<path>).",
        "open needs an http(s) url (scheme 'file:' is not allowed).",
        "open needs an http(s) url. browser open needs url=<http(s) url or bare domain>. To launch an app or a local file use act(action='open', target=<app name or path>).",
        "open needs an http(s) url (scheme 'c:' is not allowed). browser cannot open local paths. Use act(action='open', target=<path>).",
        "open needs an http(s) url.",
    ]
    results = [evo.capture_incident("browser", error) for error in variants]

    assert [r["count"] for r in results] == [1, 2, 3, 4, 5]
    rows = evo.list_incidents(tool="browser")
    assert len(rows) == 1
    assert rows[0]["count"] == 5

    # Continued captures after variants were already merged must keep
    # counting physical events — never the stored running totals, which
    # double-count after every merge.
    more = [evo.capture_incident("browser", variants[i % len(variants)]) for i in range(5)]
    assert [r["count"] for r in more] == [6, 7, 8, 9, 10]
    rows = evo.list_incidents(tool="browser")
    assert len(rows) == 1
    assert rows[0]["count"] == 10


def test_evolution_promote_incident_to_lesson_gated_and_idempotent(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    err = "open needs an http(s) url."
    evo.capture_incident("browser", err)

    # Below repeat threshold: no lesson is written.
    low = evo.promote_incident_to_lesson("browser", err)
    assert low["ok"] is False
    assert low["count"] == 1
    assert evo.list_lessons() == []

    # At threshold: exactly one ledger lesson, shape the UI can render.
    evo.capture_incident("browser", err)
    promoted = evo.promote_incident_to_lesson("browser", err)
    assert promoted["ok"] is True
    assert promoted["count"] == 2
    assert promoted["entry_id"]
    lessons = evo.list_lessons()
    assert len(lessons) == 1
    lesson = lessons[0]
    assert lesson["kind"] == "incident_lesson"
    assert lesson["status"] == "applied"
    assert lesson["tool"] == "browser"
    assert lesson["count"] == 2
    assert lesson["error"] == err
    assert lesson["fingerprint"]
    assert lesson["incident_id"]
    assert lesson["summary"]
    assert "browser" in lesson["summary"]

    # Idempotent: promoting again (even after more repeats) never duplicates.
    again = evo.promote_incident_to_lesson("browser", err)
    assert again["ok"] is True
    assert again["entry_id"] == promoted["entry_id"]
    evo.capture_incident("browser", err)
    evo.capture_incident("browser", err)
    again2 = evo.promote_incident_to_lesson("browser", err)
    assert again2["count"] == 4
    assert len(evo.list_lessons()) == 1
    # Ledger is append-only: original + two refresh rows, nothing deleted.
    assert [e["status"] for e in evo.ledger_entries()] == ["applied", "applied", "applied"]

    # Unknown incident -> explicit miss, no ledger write.
    miss = evo.promote_incident_to_lesson("browser", "totally different failure")
    assert miss["ok"] is False
    assert len(evo.list_lessons()) == 1


def test_evolution_promote_incident_to_lesson_redacts_secrets(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    err = "failed api_key=AIza123456789012345678901234"
    evo.capture_incident("shell", err)
    evo.capture_incident("shell", err)
    res = evo.promote_incident_to_lesson("shell", err)
    assert res["ok"] is True
    lessons = evo.list_lessons()
    assert len(lessons) == 1
    blob = json.dumps(lessons[0], ensure_ascii=False)
    assert "AIza123456789012345678901234" not in blob
    assert "must-not-persist" not in blob
    assert lessons[0]["error"].startswith("failed")


def test_evolution_incidents_and_antijunk_dictionary(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")

    # Anti-junk threshold: 1st implicit observation is NOT promoted
    r1 = evo.learn_dictionary_term("เม็มคอร์", "MemCore")
    assert r1["promoted"] is False and r1["count"] == 1
    assert "MemCore" not in evo.load_dictionary()["terms"]

    # 2nd implicit observation IS promoted
    r2 = evo.learn_dictionary_term("เม็มคอร์", "MemCore")
    assert r2["promoted"] is True and r2["count"] == 2
    dct = evo.load_dictionary()
    assert "MemCore" in dct["terms"]
    assert dct["phonetic_map"]["เม็มคอร์"] == "MemCore"

    # Explicit user fix promotes immediately on 1st call
    a1 = evo.learn_alias("เปิดโฟลเดอร์ฮาร์ค", r"C:\Users\dev\Workspace\hark", explicit_fix=True)
    assert a1["promoted"] is True
    assert evo.load_dictionary()["aliases"]["เปิดโฟลเดอร์ฮาร์ค"] == r"C:\Users\dev\Workspace\hark"


def test_evolution_apply_refuses_stale_target_and_rollback_preserves_later_edits(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    target = tmp_path / "calc.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    rec = evo.propose_code_patch(
        "inc-1", target, "return a - b", "return a + b",
        test_runner=lambda _path: (True, "isolated test passed"),
    )
    assert rec["status"] == "verified"

    # A human edit after verification invalidates the approval baseline.
    target.write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed after verification"):
        evo.apply_evolution(rec["entry_id"], approved_source="ui_click")
    assert "return a * b" in target.read_text(encoding="utf-8")


def test_evolution_rollback_refuses_to_clobber_later_changes(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    target = tmp_path / "calc.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    rec = evo.propose_code_patch(
        "inc-2", target, "return a - b", "return a + b",
        test_runner=lambda _path: (True, "isolated test passed"),
    )
    evo.apply_evolution(rec["entry_id"], approved_source="ui_click")
    target.write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
    rollback = evo.rollback_evolution(rec["entry_id"])
    assert rollback["ok"] is False
    assert "changed after HARK applied" in rollback["error"]
    assert "return a * b" in target.read_text(encoding="utf-8")


def test_evolution_test_runner_rejects_shell_commands(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    ok, output = evo._run_test_cmd("pytest; echo unsafe", tmp_path, 5)
    assert ok is False
    assert "only pytest" in output


def test_evolution_verified_mutating_patch_pipeline_and_rollback(tmp_path: Path):
    evo = EvolutionEngine(base_dir=tmp_path / ".hark")
    aq = DummyApprovalQueue()

    target = tmp_path / "calc.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    inc = evo.log_incident("calc", "add returned wrong sign")

    # 1) Failing test -> MUST NOT submit to ApprovalQueue, target remains untouched
    res_fail = evo.propose_code_patch(
        inc["id"], target, "return a - b", "return a * b",
        approval_queue=aq, cwd=tmp_path,
        test_runner=lambda _path: (False, "simulated assertion failure"),
    )
    assert res_fail["status"] == "rejected"
    assert res_fail["test_passed"] is False
    assert res_fail["approval_id"] is None
    assert len(aq.items) == 0
    assert "return a - b" in target.read_text(encoding="utf-8")  # untouched!

    # 2) Passing test -> target STILL untouched pending click, ApprovalQueue gets tier=4 click_only=True
    res_ok = evo.propose_code_patch(
        inc["id"], target, "return a - b", "return a + b",
        approval_queue=aq, cwd=tmp_path,
        test_runner=lambda _path: (True, "simulated assertion passed"),
    )
    assert res_ok["status"] == "verified"
    assert res_ok["test_passed"] is True
    assert res_ok["mutating"] is True
    assert res_ok["approval_id"] in aq.items
    assert aq.items[res_ok["approval_id"]]["mutating"] is True
    assert "return a - b" in target.read_text(encoding="utf-8")  # NOT mutated before click!

    # 3) Applying via voice MUST fail; applying via ui_click succeeds; rollback restores original!
    with pytest.raises(PermissionError):
        evo.apply_evolution(res_ok["entry_id"], approved_source="voice")

    applied = evo.apply_evolution(res_ok["entry_id"], approved_source="ui_click")
    assert applied["status"] == "applied"
    assert "return a + b" in target.read_text(encoding="utf-8")

    rb = evo.rollback_evolution(res_ok["entry_id"])
    assert rb["ok"] is True
    assert "return a - b" in target.read_text(encoding="utf-8")

    # Ledger is strictly append-only (proposed -> rejected, proposed -> verified -> applied -> rolled_back)
    statuses = [e["status"] for e in evo.ledger_entries()]
    assert statuses == ["proposed", "rejected", "proposed", "verified", "applied", "rolled_back"]


# =============================================================================
# 4. hark Dictate Engine
# =============================================================================

def test_win_mic_recorder_mci_commands(tmp_path: Path):
    sent: list[str] = []

    def fake_mci(cmd: str) -> tuple[int, str]:
        sent.append(cmd)
        return 0, ""

    rec = WinMicRecorder(alias="harkmic", mci_send=fake_mci)
    wav = tmp_path / "clip.wav"
    out = rec.start(output_path=wav)
    assert out == wav and rec.is_recording is True
    saved, dur_ms = rec.stop()
    assert saved == wav and rec.is_recording is False and dur_ms >= 0
    assert "open new type waveaudio alias harkmic" in sent
    assert "record harkmic" in sent
    assert "stop harkmic" in sent
    assert f'save harkmic "{wav}"' in sent
    assert sent[-1] == "close harkmic"


def test_paste_at_cursor_preserves_clipboard_and_terminal_shortcut():
    cb = FakeClipboard(initial="keep-my-clipboard")
    combos: list[tuple[int, ...]] = []

    # Standard app -> Ctrl+V
    res_std = paste_at_cursor("สวัสดีครับ", active_window="Visual Studio Code", delay_ms=0, clipboard=cb, sender=combos.append)
    assert res_std["combo"] == "ctrl+v"
    assert combos[-1] == (VK_CONTROL, VK_V)
    assert cb.get_text() == "keep-my-clipboard"

    # Terminal app -> Ctrl+Shift+V
    res_term = paste_at_cursor("pytest -q", active_window="Windows Terminal - PowerShell", delay_ms=0, clipboard=cb, sender=combos.append)
    assert res_term["combo"] == "ctrl+shift+v"
    assert combos[-1] == (VK_CONTROL, VK_SHIFT, VK_V)
    assert cb.get_text() == "keep-my-clipboard"

    # Clipboard restored even if SendInput fails
    def boom(_combo):
        raise RuntimeError("SendInput failed")

    with pytest.raises(RuntimeError):
        paste_at_cursor("oops", active_window="Notepad", delay_ms=0, clipboard=cb, sender=boom)
    assert cb.get_text() == "keep-my-clipboard"


def test_paste_at_cursor_can_keep_the_dictated_text_on_the_clipboard():
    cb = FakeClipboard(initial="old-clip")
    res = paste_at_cursor("dictated", active_window="Notepad", delay_ms=0,
                          clipboard=cb, sender=lambda _c: None, restore=False)
    assert res["clipboard_restored"] is False
    assert cb.get_text() == "dictated"


def test_dictate_engine_modes_dictionary_rewrite_and_history(tmp_path: Path):
    cb = FakeClipboard(initial="saved-user-clip")
    combos: list[tuple[int, ...]] = []

    def fake_sender(combo: tuple[int, ...]) -> None:
        combos.append(combo)
        if combo == (VK_CONTROL, VK_C):
            cb.value = "Draft email text"

    seen_ladders: list[tuple[str, ...]] = []

    def fake_transcribe(wav: Path, ladder: tuple[str, ...]) -> str:
        seen_ladders.append(ladder)
        return "เอ่อ นัดบ่ายสอง เอ้ย ไม่ใช่ บ่ายสามกับ เม็มคอร์"

    def fake_llm(sys_p: str, text: str) -> str:
        if "Translate" in sys_p:
            return "Meeting at 3pm with MemCore."
        if "Rewrite" in sys_p:
            return "Polished email: Draft email text!"
        return text

    engine = DictateEngine(
        base_dir=tmp_path / ".hark",
        transcribe_fn=fake_transcribe,
        llm_fn=fake_llm,
        clipboard=cb,
        sender=fake_sender,
    )
    engine.dictionary.add_term("เม็มคอร์", "MemCore")

    # 1) Smart mode via WAV -> verifies TRANSCRIBE_LADDER, filler removal, self-correction & dictionary
    dummy_wav = tmp_path / "sample.wav"
    dummy_wav.write_bytes(b"RIFF....WAVE")
    r_smart = engine.dictate_from_wav(dummy_wav, mode="smart", active_window="Slack", auto_paste=True, delay_ms=0)
    assert seen_ladders[0] == TRANSCRIBE_LADDER == ("gemini-3.5-transcribe", "gemini-3.5-flash-lite")
    assert r_smart["final_text"] == "บ่ายสามกับ MemCore"
    assert r_smart["pasted"] is True
    assert cb.get_text() == "saved-user-clip"

    # 2) Verbatim mode preserves fillers while normalizing dictionary term
    r_verb = engine.process_text("เอ่อ ทดสอบ เม็มคอร์", mode="verbatim")
    assert r_verb["final_text"] == "เอ่อ ทดสอบ MemCore"

    # 3) Translate English mode
    r_en = engine.process_text("ประชุมบ่ายสามกับ เม็มคอร์", mode="translate_en")
    assert r_en["final_text"] == "Meeting at 3pm with MemCore."

    # 4) Rewrite mode reads highlighted selection via Ctrl+C and pastes rewritten text back
    r_rw = engine.process_text("ทำให้สุภาพขึ้น", mode="rewrite", active_window="Outlook", auto_paste=True, delay_ms=0)
    assert r_rw["selection"] == "Draft email text"
    assert r_rw["final_text"] == "Polished email: Draft email text!"
    assert (VK_CONTROL, VK_C) in combos
    assert cb.get_text() == "saved-user-clip"

    # 5) Unicode Thai + English history search (verify Thai tone marks never cause false matches)
    hist_thai = engine.search_history("บ่ายสาม")
    assert {h["mode"] for h in hist_thai} == {"smart", "translate_en"}
    assert all(h["mode"] != "verbatim" for h in hist_thai)
    hist_en = engine.search_history("MemCore")
    assert len(hist_en) == 3


def test_mission_cancel_waits_for_inflight_brain_to_finish(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    brain_entered, release_brain = threading.Event(), threading.Event()

    def brain(messages, system=""):
        brain_entered.set()
        assert release_brain.wait(3.0)
        return {"text": "late response", "tool_calls": []}

    mid = runner.start_mission("Cancel during planning", brain, lambda name, args: {"ok": True})
    assert brain_entered.wait(2.0)
    assert runner.cancel(mid) is True
    assert runner.get_mission(mid).to_dict()["cancel_requested"] is True

    rec = runner.wait(mid, timeout=0.05)
    assert rec is not None
    assert not rec._done_ev.is_set()
    assert runner.rollback(mid)["ok"] is False

    release_brain.set()
    rec = runner.wait(mid, timeout=2.0)
    assert rec is not None and rec.state == MissionState.CANCELLED
    assert rec._done_ev.is_set()


def test_mission_cancel_during_tool_waits_before_rollback(tmp_path: Path):
    target = tmp_path / "target.txt"
    target.write_text("original", encoding="utf-8")
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    tool_entered, release_tool = threading.Event(), threading.Event()

    def brain(messages, system=""):
        return {"text": "write file", "tool_calls": [{"name": "write", "args": {"path": str(target)}}]}

    def tool(name, args):
        tool_entered.set()
        assert release_tool.wait(3.0)
        target.write_text("changed", encoding="utf-8")
        return {"ok": True}

    mid = runner.start_mission("Cancel during write", brain, tool)
    assert tool_entered.wait(2.0)
    assert runner.cancel(mid) is True
    assert runner.wait(mid, timeout=0.05) is not None
    assert not runner.get_mission(mid)._done_ev.is_set()
    blocked = runner.rollback(mid)
    assert blocked["ok"] is False and "still running" in blocked["error"]
    assert target.read_text(encoding="utf-8") == "original"

    release_tool.set()
    rec = runner.wait(mid, timeout=2.0)
    assert rec is not None and rec.state == MissionState.CANCELLED
    assert target.read_text(encoding="utf-8") == "changed"
    assert rec.tool_invocations[0]["state"] == "succeeded"
    rolled_back = runner.rollback(mid)
    assert rolled_back["ok"] is True
    assert target.read_text(encoding="utf-8") == "original"


def test_mission_approval_ttl_expiry_fails_instead_of_waiting_forever(tmp_path: Path):
    class ShortTTLApprovalQueue(ApprovalQueue):
        def propose(self, *args, **kwargs):
            kwargs["ttl"] = 0.05
            return super().propose(*args, **kwargs)

    aq = ShortTTLApprovalQueue()
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages, system=""):
        return {"text": "request approval", "tool_calls": [{"name": "deploy", "args": {}}]}

    def tool(name, args, approved=False):
        if not approved:
            return {"needs_approval": True, "tier": 2, "summary": "Deploy"}
        return {"ok": True}

    mid = runner.start_mission("Approval expiry", brain, tool, approval_queue=aq)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        rec = runner.get_mission(mid)
        if rec and rec.state == MissionState.WAITING_APPROVAL:
            break
        time.sleep(0.005)

    rec = runner.wait(mid, timeout=2.0)
    assert rec is not None and rec.state == MissionState.FAILED
    assert "Approval expired" in rec.error
    assert aq.list_all()[0].status == "expired"


def test_mission_journal_restores_completed_history_and_snapshot(tmp_path: Path):
    journal_path = tmp_path / "missions.sqlite3"
    snapshot_root = tmp_path / "snapshots"
    target = tmp_path / "report.txt"
    target.write_text("original", encoding="utf-8")
    runner = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)

    def brain(messages, system=""):
        if not any(m.get("role") == "tool" for m in messages):
            return {"text": "write report", "tool_calls": [{"name": "write", "args": {"path": str(target)}}]}
        return {"text": "report updated", "tool_calls": []}

    def tool(name, args):
        target.write_text("updated", encoding="utf-8")
        return {"ok": True}

    mid = runner.start_mission("Update report", brain, tool)
    finished = runner.wait(mid, timeout=3.0)
    assert finished is not None and finished.state == MissionState.DONE
    assert target.read_text(encoding="utf-8") == "updated"

    recovered = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)
    restored = recovered.get_mission(mid)
    assert restored is not None
    assert restored.state == MissionState.DONE
    assert restored.goal == "Update report"
    assert restored.result == "report updated"
    assert str(target.resolve()) in restored.snapshot.files_touched

    rollback = recovered.rollback(mid)
    assert rollback["ok"] is True
    assert target.read_text(encoding="utf-8") == "original"


def test_mission_snapshot_is_durable_before_tool_side_effect(tmp_path: Path):
    journal_path = tmp_path / "missions.sqlite3"
    snapshot_root = tmp_path / "snapshots"
    target = tmp_path / "protected.txt"
    target.write_text("before", encoding="utf-8")
    runner = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)
    checked = threading.Event()

    def brain(messages, system=""):
        if checked.is_set():
            return {"text": "done", "tool_calls": []}
        return {"text": "mutate", "tool_calls": [{"name": "mutate", "args": {"path": str(target)}}]}

    def tool(name, args):
        recs = runner.list_missions()
        mid = recs[0]["id"]
        manifest_path = snapshot_root / mid / "manifest.json"
        assert manifest_path.is_file(), "write-ahead manifest must exist before the tool starts"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entry = next(row for row in manifest["entries"] if row["path"] == str(target.resolve()))
        backup = snapshot_root / mid / entry["backup_path"]
        assert backup.read_text(encoding="utf-8") == "before"
        assert target.read_text(encoding="utf-8") == "before"
        checked.set()
        target.write_text("after", encoding="utf-8")
        return {"ok": True}

    mid = runner.start_mission("Protect file before mutation", brain, tool)
    finished = runner.wait(mid, timeout=3.0)
    assert checked.is_set()
    assert finished is not None and finished.state == MissionState.DONE
    assert target.read_text(encoding="utf-8") == "after"


def test_restart_marks_active_mission_interrupted_and_recovers_snapshot(tmp_path: Path):
    journal_path = tmp_path / "missions.sqlite3"
    snapshot_root = tmp_path / "snapshots"
    target = tmp_path / "inflight.txt"
    target.write_text("stable", encoding="utf-8")
    runner = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)
    tool_started, release_tool = threading.Event(), threading.Event()
    brain_calls = {"count": 0}

    def brain(messages, system=""):
        brain_calls["count"] += 1
        if brain_calls["count"] == 1:
            return {"text": "edit in flight", "tool_calls": [{"name": "edit", "args": {"path": str(target)}}]}
        return {"text": "finished", "tool_calls": []}

    def tool(name, args):
        target.write_text("partial", encoding="utf-8")
        tool_started.set()
        assert release_tool.wait(3.0)
        return {"ok": True}

    mid = runner.start_mission("Interrupted file edit", brain, tool)
    assert tool_started.wait(2.0)

    restarted = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)
    recovered = restarted.get_mission(mid)
    assert recovered is not None
    assert recovered.state == MissionState.INTERRUPTED
    assert recovered._done_ev.is_set()
    invocations = recovered.to_dict()["tool_invocations"]
    assert len(invocations) == 1
    assert invocations[0]["state"] == "unknown"
    assert "Do not replay automatically" in invocations[0]["recovery_note"]
    assert "automatic resume is disabled" in recovered.error
    assert brain_calls["count"] == 1, "recovery must never replay the mission"

    rollback = restarted.rollback(mid)
    assert rollback["ok"] is True
    assert target.read_text(encoding="utf-8") == "stable"
    release_tool.set()
    runner.wait(mid, timeout=2.0)


def test_snapshot_rollback_fails_closed_on_missing_or_corrupt_backup(tmp_path: Path):
    journal_path = tmp_path / "missions.sqlite3"
    snapshot_root = tmp_path / "snapshots"
    target = tmp_path / "keep.txt"
    target.write_text("original", encoding="utf-8")
    runner = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)

    def brain(messages, system=""):
        if not any(m.get("role") == "tool" for m in messages):
            return {"text": "write", "tool_calls": [{"name": "write", "args": {"path": str(target)}}]}
        return {"text": "done", "tool_calls": []}

    def tool(name, args):
        target.write_text("changed", encoding="utf-8")
        return {"ok": True}

    mid = runner.start_mission("Corrupt backup test", brain, tool)
    assert runner.wait(mid, timeout=3.0).state == MissionState.DONE
    manifest_path = snapshot_root / mid / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    backup = snapshot_root / mid / manifest["entries"][0]["backup_path"]
    backup.write_text("tampered", encoding="utf-8")

    restarted = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)
    result = restarted.rollback(mid)
    assert result["ok"] is False
    assert "checksum mismatch" in " ".join(result["errors"])
    assert target.read_text(encoding="utf-8") == "changed"


def test_noop_tool_does_not_leave_stale_snapshot_entry(tmp_path: Path):
    journal_path = tmp_path / "missions.sqlite3"
    snapshot_root = tmp_path / "snapshots"
    target = tmp_path / "later.txt"
    runner = MissionRunner(snapshot_root=snapshot_root, journal_path=journal_path)

    def brain(messages, system=""):
        if not any(m.get("role") == "tool" for m in messages):
            return {"text": "inspect only", "tool_calls": [{"name": "inspect", "args": {"path": str(target)}}]}
        return {"text": "inspection complete", "tool_calls": []}

    mid = runner.start_mission("No-op inspection", brain, lambda name, args: {"ok": True})
    finished = runner.wait(mid, timeout=3.0)
    assert finished is not None and finished.state == MissionState.DONE
    assert finished.snapshot.files_touched == []

    # A later unrelated file at the same path must not be removed by this mission's rollback.
    target.write_text("created later", encoding="utf-8")
    rollback = runner.rollback(mid)
    assert rollback["ok"] is True
    assert target.read_text(encoding="utf-8") == "created later"



def test_mission_tool_invocation_ledger_is_compact_and_verified(tmp_path: Path):
    journal_path = tmp_path / "missions.sqlite3"
    runner = MissionRunner(snapshot_root=tmp_path / "snaps", journal_path=journal_path)

    def brain(messages, system=""):
        if not any(m.get("role") == "tool" for m in messages):
            return {
                "text": "inspect status",
                "tool_calls": [{
                    "id": "provider-call-42",
                    "name": "inspect",
                    "args": {"query": "status", "api_key": "private-token-value"},
                }],
            }
        return {"text": "Inspection complete", "tool_calls": []}

    def tool(name, args):
        return {"ok": True, "verification": {"ok": True, "method": "postcondition"}}

    mid = runner.start_mission("Inspect status", brain, tool)
    rec = runner.wait(mid, timeout=3.0)
    assert rec is not None and rec.state == MissionState.DONE
    assert len(rec.tool_invocations) == 1

    invocation = rec.tool_invocations[0]
    assert invocation["state"] == "succeeded"
    assert invocation["verification_status"] == "passed"
    assert invocation["call_id"] == "provider-call-42"
    assert invocation["attempt_count"] == 1
    assert invocation["argument_keys"] == ["api_key", "query"]
    assert len(invocation["args_digest"]) == 64
    assert len(invocation["correlation_key"]) == 64
    assert len(invocation["result_digest"]) == 64
    assert "private-token-value" not in json.dumps(invocation, ensure_ascii=False)

    # The compact ledger survives a fresh process through the durable journal.
    restored = MissionRunner(snapshot_root=tmp_path / "snaps", journal_path=journal_path)
    persisted = restored.get_mission(mid)
    assert persisted is not None
    assert persisted.tool_invocations[0]["state"] == "succeeded"
    assert persisted.tool_invocations[0]["args_digest"] == invocation["args_digest"]



def test_mission_tool_exception_is_unknown_not_definite_failure(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages, system=""):
        if not any(m.get("role") == "tool" for m in messages):
            return {"text": "submit action", "tool_calls": [{"name": "external_write", "args": {"target": "remote"}}]}
        return {"text": "Action outcome requires review", "tool_calls": []}

    def tool(name, args):
        raise TimeoutError("connection dropped after request dispatch")

    mid = runner.start_mission("Perform remote write", brain, tool)
    rec = runner.wait(mid, timeout=3.0)
    assert rec is not None
    assert rec.tool_invocations[0]["state"] == "unknown"
    assert "connection dropped" in rec.steps[0]["error"]



def test_mission_does_not_claim_done_for_unverified_browser_action(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    prompts = []

    def brain(messages, system=""):
        prompts.append(system)
        if not any(m.get("role") == "tool" for m in messages):
            return {
                "text": "Click the Save button",
                "tool_calls": [{"name": "browser", "args": {"action": "click", "ref": 1}}],
            }
        return {"text": "The save completed successfully", "tool_calls": []}

    def tool(name, args):
        return {
            "status": "clicked",
            "driver": "bsk",
            "outcome": "command_completed_unverified",
            "dispatch_state": "dispatched",
            "retry_safe": False,
            "retryable": False,
            "recovery_action": "snapshot_and_inspect",
            "verification": {
                "command_completed": True,
                "reported_ok": True,
                "effect_confirmed": False,
                "verification_level": "command_acknowledged",
            },
        }

    mid = runner.start_mission("Save the record in the browser", brain, tool)
    rec = runner.wait(mid, timeout=3.0)

    assert rec is not None
    assert rec.state == MissionState.FAILED
    invocation = rec.tool_invocations[0]
    assert invocation["state"] == "unknown"
    assert invocation["outcome"] == "command_completed_unverified"
    assert invocation["verification_status"] == "unverified"
    assert "unverified" in rec.error.lower()
    assert any("never treat browser actions" in prompt.lower() for prompt in prompts)


def test_mission_verifier_can_confirm_objective_after_unverified_browser_command(tmp_path: Path):
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages, system=""):
        if not any(m.get("role") == "tool" for m in messages):
            return {
                "text": "Perform browser save",
                "tool_calls": [{"name": "browser", "args": {"action": "click", "ref": 1}}],
            }
        return {"text": "Objective verified independently", "tool_calls": []}

    def tool(name, args):
        return {
            "status": "clicked",
            "outcome": "command_completed_unverified",
            "verification": {"command_completed": True, "effect_confirmed": False},
        }

    mid = runner.start_mission(
        "Save and verify record", brain, tool,
        verifier=lambda _rec: (True, "The saved record is present."),
    )
    rec = runner.wait(mid, timeout=3.0)

    assert rec is not None and rec.state == MissionState.DONE
    assert rec.tool_invocations[0]["state"] == "unknown"
    assert rec.tool_invocations[0]["verification_status"] == "unverified"



def test_mission_browser_read_then_url_fetch_reaches_agent_with_sources(tmp_path: Path, monkeypatch):
    import hark_tools
    from hark.tools import browser as web
    from hark.tools.browser import BrowserSession

    class Page:
        url = "https://example.com/release-notes"
        def title(self): return "Release Notes"
        def evaluate(self, _js): return "The page says version 2 adds voice mode."

    class Pool:
        FAST_TEXT_LADDER = []
        def generate_text(self, prompt, **_kwargs):
            assert "Version 2 adds voice mode." in prompt
            return {"text": "Version 2 adds voice mode.", "model": "test-model"}

    class Core:
        PROGRESS_BUS = None
        def _pool(self): return Pool()
        def resolve_api_key(self): return "", None

    session = BrowserSession()
    session.page = Page()
    monkeypatch.setattr(web, "SESSION", session)
    monkeypatch.setattr(hark_tools, "_core", lambda: Core())
    monkeypatch.setattr(
        hark_tools, "_fetch_url_text",
        lambda _url: ("Release Notes", "Version 2 adds voice mode."),
    )

    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    dispatched = []

    def tool(name, args):
        dispatched.append(name)
        if name == "browser":
            return hark_tools.v3_browser(args)
        if name == "ask_web":
            return hark_tools.ask_web(args)
        raise AssertionError(f"Unexpected tool: {name}")

    def brain(messages, system=""):
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        if not tool_messages:
            return {"text": "Read the current release page", "tool_calls": [
                {"name": "browser", "args": {"action": "read"}},
            ]}
        if len(tool_messages) == 1:
            browser_output = json.loads(tool_messages[0]["content"])
            assert "version 2 adds voice mode" in browser_output["text"].lower()
            return {"text": "Fetch and summarize the same release URL", "tool_calls": [
                {"name": "ask_web", "args": {
                    "url": "https://example.com/release-notes",
                    "query": "What changed?",
                }},
            ]}
        fetched = json.loads(tool_messages[1]["content"])
        assert fetched["sources"] == ["Release Notes"]
        assert fetched["model"] == "test-model"
        return {"text": "Version 2 adds voice mode, according to the release notes.", "tool_calls": []}

    mid = runner.start_mission("Read and summarize the release notes", brain, tool)
    rec = runner.wait(mid, timeout=3.0)

    assert rec is not None and rec.state == MissionState.DONE, rec.error
    assert dispatched == ["browser", "ask_web"]
    assert "Version 2 adds voice mode" in rec.result
    assert [item["state"] for item in rec.tool_invocations] == ["succeeded", "succeeded"]



def test_mission_verification_status_respects_effect_confirmation():
    from hark.agent.runner import _verification_status

    assert _verification_status({"verification": {
        "command_completed": True, "effect_confirmed": False,
    }}) == "unverified"
    assert _verification_status({"verification": {
        "command_completed": True, "effect_confirmed": True,
    }}) == "passed"
    assert _verification_status({"verification": {
        "command_completed": False, "effect_confirmed": False,
        "verification_level": "precondition_rejected",
    }}) == "failed"


def test_mission_verifier_sees_the_final_answer(tmp_path: Path):
    """The verifier ran before rec.result was assigned, so every verified mission ended FAILED."""
    seen: list[str] = []
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        return {"text": "All three slides are rebuilt and the deck is exported.", "tool_calls": []}

    def verifier(rec: Any) -> tuple[bool, str]:
        seen.append(str(getattr(rec, "result", "")))
        return (bool(rec.result), "" if rec.result else "The mission ended without a written result.")

    mid = runner.start_mission("rebuild the deck", brain, lambda n, a: {"ok": True},
                               max_steps=3, verifier=verifier)
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None
    assert seen == ["All three slides are rebuilt and the deck is exported."]
    assert rec.state.value == "done", (rec.state, rec.error)
    assert rec.result.startswith("All three slides")


def test_a_second_brain_turn_sends_openai_shaped_tool_calls(tmp_path: Path):
    """The assistant tool_calls had no type/function and the tool reply had no tool_call_id, so
    every openai_compat mission died with 'tool calls and tool results do not match' (code 11148)."""
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")
    turns: list[list[dict[str, Any]]] = []

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        turns.append([dict(m) for m in messages])
        if len(turns) == 1:
            return {"text": "checking", "tool_calls": [{"id": "call_abc", "name": "probe", "arguments": {"a": 1}}]}
        return {"text": "done", "tool_calls": []}

    mid = runner.start_mission("probe twice", brain, lambda n, a: {"ok": True}, max_steps=3)
    runner.wait(mid, timeout=5.0)
    assert len(turns) == 2, turns
    second = turns[1]
    assistant = [m for m in second if m.get("role") == "assistant" and m.get("tool_calls")][0]
    call = assistant["tool_calls"][0]
    assert call["type"] == "function" and call["id"] == "call_abc"
    assert call["function"]["name"] == "probe"
    assert json.loads(call["function"]["arguments"]) == {"a": 1}
    tool_msg = [m for m in second if m.get("role") == "tool"][0]
    assert tool_msg["tool_call_id"] == "call_abc"


def test_cancelling_a_parked_mission_leaves_no_live_approval(tmp_path: Path):
    """The queue item stayed pending after cancel; answering it later reported 'approved' and ran nothing."""
    aq = DummyApprovalQueue()
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        return {"text": "writing", "tool_calls": [{"name": "files", "args": {"path": "a.md"}}]}

    def tool_executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"status": "needs_approval", "mutating": True}

    mid = runner.start_mission("write a file", brain, tool_executor, approval_queue=aq, max_steps=4)
    for _ in range(50):
        rec = runner.get_mission(mid)
        if rec is not None and rec.pending_approval:
            break
        time.sleep(0.05)
    assert rec is not None and rec.pending_approval, "the mission must park on the approval"
    aid = rec.pending_approval["approval_id"]
    runner.cancel(mid)
    runner.wait(mid, timeout=5.0)
    assert aq.items[aid]["status"] != "pending", "a cancelled mission must not leave a live card"


def test_3_strike_counts_failures_across_different_tools(tmp_path: Path):
    """Alternating two failing tools reset the streak every turn, so the guard never fired."""
    runner = MissionRunner(snapshot_root=tmp_path / "snaps", strike_limit=3)
    turns = {"n": 0}

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        turns["n"] += 1
        name = "tool_a" if turns["n"] % 2 else "tool_b"
        return {"text": "trying", "tool_calls": [{"name": name, "args": {}}]}

    mid = runner.start_mission("spin", brain, lambda n, a: {"error": "broken"}, max_steps=10)
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None
    assert rec.state == MissionState.FAILED
    assert "3-strike" in rec.error, rec.error
    assert len(rec.steps) == 3, f"the guard must stop at 3 failures, ran {len(rec.steps)}"


def test_rollback_admits_what_it_could_not_revert(tmp_path: Path):
    """rollback answered ok:true while reverting nothing for a shell mutation."""
    runner = MissionRunner(snapshot_root=tmp_path / "snaps")

    def brain(messages: list[dict[str, Any]], system: str = "") -> dict[str, Any]:
        return {"text": "done", "tool_calls": [{"name": "shell", "args": {"command": "echo hacked > notes.txt"}}]}

    mid = runner.start_mission("mutate by shell", brain, lambda n, a: {"ok": True}, max_steps=3)
    rec = runner.wait(mid, timeout=5.0)
    assert rec is not None
    out = runner.rollback(mid)
    assert out.get("uncovered") == ["shell"], out
    assert "Verify by hand" in str(out.get("warning")), out


def test_the_journal_clips_what_it_persists(tmp_path: Path):
    """The journal rewrote the whole payload per transition, so one big step slowed every later one."""
    from hark.agent.runner import MissionJournal, MissionRecord

    journal = MissionJournal(tmp_path / "m.sqlite3")
    rec = MissionRecord(id="m1", goal="g", state=MissionState.EXECUTING)
    rec.steps = [{"step": 1, "tool": "browser", "output": {"text": "y" * 50000}}]
    journal.save(rec)
    stored = journal.load_all()[0]["steps"][0]["output"]
    assert stored["_chars"] >= 50000
    assert len(stored["_clipped"]) <= 2000
    assert len(rec.steps[0]["output"]["text"]) == 50000, "the live record keeps the full output"
