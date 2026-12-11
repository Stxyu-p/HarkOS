"""Wave 1 Task 4 tests: call-scoped click-only ApprovalScopeStore, auto-resume parked tools & SSE notice."""

import pytest
from hark.core.approvals import ApprovalQueue, ApprovalScopeStore
from hark.tools.registry import ToolPipeline, ToolRegistry, ToolSpec
import hark_api
import hark_core


def test_scope_store_requires_verified_ui_click_receipt():
    store = ApprovalScopeStore()
    # Voice cannot grant scope; ui_click without a verified receipt cannot either
    with pytest.raises(PermissionError):
        store.grant("files:write:hark", source="voice")
    with pytest.raises(PermissionError):
        store.grant("shell:destructive", source="ui_click")
    queue = ApprovalQueue()
    item = queue.propose("files", "Write a file", payload={"path": "a.py"})
    proof = queue.issue_proof(item.id, session_id="ui-session")
    receipt_item = queue.answer(item.id, True, source="ui_click", proof=proof["proof"], session_id="ui-session")
    store.grant("files:write:hark", source="ui_click", approval_receipt=receipt_item.approval_receipt)
    assert store.is_allowed("files:write:hark") is True
    assert store.is_allowed("files:write:hark", mutating=False) is True
    assert store.is_allowed("other:scope") is False
    assert store.clear() == 1
    assert store.is_allowed("files:write:hark") is False


def test_direct_parked_tool_auto_resumes_and_emits_sse(monkeypatch):
    executed = []
    q = ApprovalQueue()
    scopes = ApprovalScopeStore()
    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            name="demo_write",
            description="d",
            label="Wrote",
            mutating=True,
            handler=lambda args, ctx: (executed.append(args), {"status": "applied", "path": args["path"]})[1],
        )
    )
    pipe = ToolPipeline(reg, approval_queue=q, scope_store=scopes)
    parked = pipe.execute("demo_write", {"path": "a.py"}, {})
    assert parked["status"] == "needs_approval"
    aid = parked["approval_id"]

    emitted = []
    monkeypatch.setattr(hark_core, "APPROVAL_QUEUE", q)
    monkeypatch.setattr(hark_core, "APPROVAL_SCOPES", scopes)
    monkeypatch.setattr(hark_core, "run_server_tool", lambda n, a, c=None: pipe.execute(n, a, c or {}))
    monkeypatch.setattr(hark_core.PROGRESS_BUS, "emit", lambda *a, **kw: emitted.append((a, kw)))

    proof = q.issue_proof(aid, session_id="ui-session")
    res = hark_api._answer_approval_sync(
        hark_core, aid, True, "ui_click", scope_grant=True,
        proof=proof["proof"], session_id="ui-session",
    )
    assert res["ok"] is True
    assert res["resumed_result"]["status"] == "applied"
    assert len(executed) == 1
    assert any(a[0] == "approval" and a[1] == "resolved" for a, _ in emitted)
    # Second call in same scope runs automatically without parking
    second = pipe.execute("demo_write", {"path": "b.py"}, {})
    assert second["status"] == "applied"


def test_voice_scope_grant_rejected_by_answer_sync(monkeypatch):
    q = ApprovalQueue()
    scopes = ApprovalScopeStore()
    item = q.propose("files", "Write a.py", payload={"tool": "files", "args": {"action": "write"}, "scope_key": "files:write:hark"})
    monkeypatch.setattr(hark_core, "APPROVAL_QUEUE", q)
    monkeypatch.setattr(hark_core, "APPROVAL_SCOPES", scopes)
    with pytest.raises(PermissionError):
        hark_api._answer_approval_sync(hark_core, item.id, True, "voice", scope_grant=True)


def test_notify_timer_emits_timer_fired_progress_event(monkeypatch):
    import hark_tools

    emitted = []
    monkeypatch.setattr(hark_core.PROGRESS_BUS, "emit", lambda *a, **kw: emitted.append((a, kw)))
    monkeypatch.setattr(hark_tools, "_tts_muted", lambda: True)
    monkeypatch.setattr(hark_core._tts().SPEAKER, "speak", lambda *a, **kw: {"engine": "stub"})
    hark_tools._notify_timer("standup", 60)
    assert any(a[0] == "timer" and a[1] == "fired" and a[2] == "standup" for a, _ in emitted)
