"""Wave 2 Task 1 tests: Wave 1 Polish Bundle (P1-P8)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import pytest

import hark_api
import hark_core
import hark_mcp
import hark_tools
from hark.agent import dictate_live
from hark.core.approvals import ApprovalQueue, ApprovalScopeStore
from hark.tools.bsk_driver import BskLiveDriver
from hark.tools.registry import ToolPipeline, ToolRegistry, ToolSpec, _scan_args_for_secrets, derive_scope_key

ROOT = Path(__file__).resolve().parent.parent


def test_p1_disabled_tools_hides_posix_only_on_windows():
    disabled = dict(hark_tools.REGISTRY.disabled_tools(hark_core.DEFAULT_SETTINGS))
    if os.name != "posix":
        assert "run_readonly" not in disabled


def test_p2_retry_forwards_actual_decision_source():
    seen_sources = []
    q = ApprovalQueue()
    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            name="demo_t2",
            description="d",
            label="Demo",
            mutating=True,
            handler=lambda args, ctx: (seen_sources.append(ctx.get("approval_source")), {"ok": True})[1],
        )
    )
    pipe = ToolPipeline(reg, approval_queue=q)
    parked = pipe.execute("demo_t2", {"x": 1}, {})
    q.answer(parked["approval_id"], True, source="voice")
    assert seen_sources == ["voice"]


def test_p3_mcp_reconnect_catches_exited_before_replying(monkeypatch):
    attempts = {"n": 0}

    class FakeSession:
        def request(self, method, params=None, timeout=15.0):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("MCP server exited before replying.")
            return {"ok": True}

    monkeypatch.setattr(hark_mcp, "_session_for", lambda server, cfg: FakeSession())
    monkeypatch.setattr(hark_mcp, "_close_session", lambda server: None)
    assert hark_mcp._rpc_exchange({"command": "echo"}, "tools/list", {}, server="demo") == {"ok": True}
    assert attempts["n"] == 2


def test_p4_pcm16_rms_exported_in_all():
    assert "pcm16_rms" in dictate_live.__all__


def test_p5_bsk_driver_thread_safe_and_caches_active_url_and_labels():
    calls = []

    def fake_run(argv, **_kw):
        calls.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "snapshot" in argv or "sync" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                '{"url":"https://github.com/Stxyu-p/hark","nodes":[{"ref":"@e1","name":"Next page"}]}',
                "",
            )
        return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")

    drv = BskLiveDriver(binary="bsk.exe", runner=fake_run)
    assert drv.available(timeout=0.5) is True
    snap = drv.snapshot()
    assert snap["status"] == "snapshot"
    assert drv.active_tab_url == "https://github.com/Stxyu-p/hark"
    assert drv.label_for_ref(1) == "Next page"

    # Important #5: switch_tab must update active_tab_url and clear stale _ref_labels
    drv2 = BskLiveDriver(
        binary="bsk.exe",
        runner=lambda argv, **_kw: subprocess.CompletedProcess(
            argv, 0,
            '[{"id":"9","scope":"agent","title":"Docs","url":"https://docs.python.org/3/"}]' if ("tab" in argv and "list" in argv) else '{"ok":true}',
            "",
        ),
    )
    drv2._active_tab_url = "https://old.example.com/"
    drv2._ref_labels = {1: "Old button"}
    drv2.switch_tab("Docs")
    assert drv2.active_tab_url == "https://docs.python.org/3/"
    assert drv2.label_for_ref(1) == ""


def test_p6_derive_scope_key_and_empty_scope_forbids_scope_grant(monkeypatch):
    assert derive_scope_key("files", {"action": "write", "path": "README.md"}) == "files:write:_root_"
    assert derive_scope_key("files", {"action": "write", "path": "hark/core.py"}) == "files:write:hark"
    assert derive_scope_key("browser", {"action": "click", "url": "https://example.com/a"}) == "browser:interact:example.com"
    # Unknown browser host returns empty string (never blanket "active")
    monkeypatch.setattr("hark.tools.bsk_driver.BSK_DRIVER._active_tab_url", "", raising=False)
    monkeypatch.setattr("hark.tools.browser.SESSION.current_url", lambda: "", raising=False)
    assert derive_scope_key("browser", {"action": "click", "ref": 2}) == ""

    # Empty scope_key MUST forbid scope_grant instead of falling back to a blanket scope
    q = ApprovalQueue()
    scopes = ApprovalScopeStore()
    item = q.propose("browser", "Click", payload={"tool": "browser", "args": {"action": "click"}, "scope_key": ""})
    monkeypatch.setattr(hark_core, "APPROVAL_QUEUE", q)
    monkeypatch.setattr(hark_core, "APPROVAL_SCOPES", scopes)
    with pytest.raises(PermissionError):
        hark_api._answer_approval_sync(hark_core, item.id, True, "ui_click", scope_grant=True)


def test_nested_dict_secret_scan_blocks_hidden_env():
    from hark.core.policy import is_secret_path
    reason = _scan_args_for_secrets({"params": {"path": ".env"}}, is_secret_path)
    assert reason is not None


def test_p7_css_and_dead_approval_cleanup():
    css = (ROOT / "src/standalone/app.css").read_text(encoding="utf-8")
    studio_js = (ROOT / "src/standalone/js/views/studio.js").read_text(encoding="utf-8")
    pill_js = (ROOT / "src/standalone/js/approval_pill.js").read_text(encoding="utf-8")
    assert "function renderStudioApproval" not in studio_js
    assert "scopeKey" in pill_js
    assert "overflow-y: auto" in css


def test_p8_browser_media_action_auto_heals_and_self_inspect_hints():
    assert hark_tools._browser_mutating({"action": "media_action", "media_action": "search_in_tab"}, {}) is False
    spec = hark_tools.REGISTRY.get("self_inspect")
    assert spec is not None
    assert "turn_detection" in spec.routing_hint or "turn_detection" in spec.properties["key"]["description"]
