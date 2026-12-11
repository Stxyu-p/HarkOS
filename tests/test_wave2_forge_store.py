"""Wave 2 Task 2 & 3 tests: Unified Forge Store, Starter Widgets CSP/XSS, CSS Adapters, Router & Auto-Rollback."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import pytest

from hark.forge.store import ForgeStore, validate_css_selector
from hark.forge.widgets import STRICT_WIDGET_CSP, render_widget, validate_widget_html
from hark.forge.router import find_overlap, resolve_forge_item
from hark.tools.bsk_driver import BskLiveDriver


def test_forge_store_seeds_starters_and_auto_rollbacks_after_two_failures(tmp_path: Path):
    store = ForgeStore(base_dir=tmp_path / "forge")
    items = store.list_items()
    ids = {it["id"] for it in items}
    for wid in ("diagram", "compare_table", "chart", "step_guide", "code_diff", "animated_scene"):
        assert wid in ids
    assert "youtube_media" in ids and "spotify_media" in ids
    assert "work_mode" in ids and "morning_brief" in ids

    # Update an item to v2, fail twice consecutively -> auto-rollback to v1
    v1 = store.get_item("work_mode")
    assert v1 is not None and v1["version"] == 1
    v2 = {**v1, "description": "Broken v2", "spec": {"steps": [{"tool": "screen", "args": {"action": "time"}}]}}
    saved = store.upsert_item(v2)
    assert saved["version"] == 2

    r1 = store.record_run("work_mode", ok=False, elapsed_ms=12.0, error="boom1")
    assert r1["rolled_back"] is False
    r2 = store.record_run("work_mode", ok=False, elapsed_ms=15.0, error="boom2")
    assert r2["rolled_back"] is True
    assert r2["restored_version"] == 1
    restored = store.get_item("work_mode")
    assert restored is not None and restored["description"] == v1["description"]


def test_starter_widgets_render_escaped_svg_with_strict_csp_and_block_xss(tmp_path: Path):
    store = ForgeStore(base_dir=tmp_path / "w_seed")
    # Render all 6 starter widgets with malicious XSS payloads in data -> escaped & valid
    xss_payload = '<script>alert(1)</script><img src="//evil.test/x" onerror="fetch(1)">'
    for wid, data in (
        ("diagram", {"title": xss_payload, "nodes": ["A", xss_payload], "edges": [["A", xss_payload]]}),
        ("compare_table", {"title": "Compare", "columns": ["Item", "Score"], "rows": [[xss_payload, "95"]]}),
        ("chart", {"title": "Latency", "bars": [{"label": xss_payload, "value": 80}, {"label": "B", "value": 40}]}),
        ("step_guide", {"title": "Steps", "steps": [{"title": xss_payload, "status": "done"}]}),
        ("code_diff", {"title": "Diff", "before": "old()", "after": xss_payload}),
        ("animated_scene", {"title": xss_payload, "subtitle": "pulse", "theme": "orbit"}),
    ):
        item = store.get_item(wid)
        assert item is not None
        out = render_widget(item, data)
        assert out["ok"] is True
        assert STRICT_WIDGET_CSP in out["html"]
        assert "<script" not in out["html"].lower()
        assert "&lt;script&gt;" in out["html"] or wid == "code_diff"

    # Direct HTML safety validator rejects script, external URL, event handlers, entity-encoded XSS
    for bad_html in (
        "<script>alert(1)</script>",
        '<img src="https://evil.com/a.png">',
        '<img src="//evil.com/a.png">',
        '<div onclick="alert(1)">hi</div>',
        '<div style="background:url(https://evil.com)">x</div>',
        "&#60;script&#62;alert(1)&#60;/script&#62;",
        "<iframe src='x'></iframe>",
        "<meta http-equiv='refresh' content='0;url=https://evil.com'>",
    ):
        ok, _reason = validate_widget_html(bad_html)
        assert ok is False, f"Expected rejection for: {bad_html}"


def test_css_selector_validation_and_bsk_driver_json_adapter_injection_guard():
    ok, _ = validate_css_selector('a#video-title, [data-testid="tracklist-row"]')
    assert ok is True
    for bad in (
        "a; alert(1)//",
        "div { background: url(https://evil.test); }",
        "<script>x</script>",
        "a[href=javascript:alert(1)]",
        "a\nwindow.evil()",
    ):
        good, _ = validate_css_selector(bad)
        assert good is False, f"Expected CSS rejection for: {bad}"

    seen_argv = []

    def fake_run(argv, **_kw):
        seen_argv.append(argv)
        if "status" in argv:
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")
        if "tab" in argv and "list" in argv:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps([{"id": "7", "scope": "agent", "title": "YT", "url": "https://www.youtube.com/watch?v=1"}]),
                "",
            )
        return subprocess.CompletedProcess(argv, 0, '{"ok":true}', "")

    drv = BskLiveDriver(
        binary="bsk.exe",
        runner=fake_run,
        adapter_loader=lambda site: {
            "selectors": {
                "next_button": ".custom-next-btn",
                "bad_injection": "div; alert(1)//",
            }
        },
    )
    res = drv.media_tab("next", site="youtube")
    assert res.get("ok") is True
    eval_cmd = [c for c in seen_argv if "evaluate" in c][0]
    js_str = [a for a in eval_cmd if "const p =" in a][0]
    assert ".custom-next-btn" in js_str
    assert "alert(1)" not in js_str


def test_in_memory_router_matches_thai_triggers_and_detects_overlap(tmp_path: Path):
    store = ForgeStore(base_dir=tmp_path / "forge")
    items = store.list_items()
    hit = resolve_forge_item("โหมดทำงาน", items)
    assert hit is not None and hit["id"] == "work_mode"
    hit2 = resolve_forge_item("เปรียบเทียบตัวเลือก", items, kind="widget")
    assert hit2 is not None and hit2["id"] == "compare_table"

    dup_candidate = {
        "id": "work_mode_v2_dup",
        "kind": "routine",
        "name": "Work Mode",
        "description": "Start work mode routine",
        "triggers": ["โหมดทำงาน", "work mode"],
        "spec": store.get_item("work_mode")["spec"],
    }
    ov = find_overlap(dup_candidate, items)
    assert ov is not None and ov[0]["id"] == "work_mode" and ov[1] >= 0.72


def test_script_sandbox_ast_allowlist_and_isolated_subprocess(monkeypatch):
    from hark.forge.sandbox import run_sandboxed_script, validate_script_ast

    # Review Focus #1: reject all classic Python sandbox escape vectors
    for evil in (
        "import os\ndef run(p): return os.environ",
        "import subprocess\ndef run(p): return 1",
        "import urllib.request\ndef run(p): return 1",
        "def run(p): return open('keys.json').read()",
        "def run(p): return getattr(p, '__class__')",
        "def run(p): return ().__class__.__mro__[1].__subclasses__()",
        "from importlib import import_module\ndef run(p): return import_module('os')",
        "def run(p): return eval('1+1')",
    ):
        ok, _ = validate_script_ast(evil)
        assert ok is False, f"AST failed to block: {evil}"

    # Safe script executes cleanly in isolated subprocess with stripped env
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSuperSecretTestKey999999")
    good = "import math\ndef run(p): return {'hyp': round(math.hypot(p['a'], p['b']), 2)}"
    out = run_sandboxed_script(good, {"a": 3, "b": 4}, timeout_s=5.0)
    assert out["ok"] is True and out["result"] == {"hyp": 5.0}

    # Output cap (<= 64 KB) prevents OOM DoS
    noisy = "def run(p): return 'x' * 200000"
    capped = run_sandboxed_script(noisy, {}, timeout_s=5.0, max_stdout_bytes=4096)
    assert capped["ok"] is False and "byte cap" in capped["error"]


def test_evolver_bans_gemma_blocks_routine_recursion_and_non_escalating_mutation(tmp_path: Path, monkeypatch):
    import hark_core
    import hark_tools
    from hark.forge.evolver import ForgeEvolver, check_model_allowed, execute_routine

    # Runtime-safe ValueError (never assert) on banned gemma-4-31b-it
    with pytest.raises(ValueError):
        check_model_allowed("gemma-4-31b-it")

    store = ForgeStore(base_dir=tmp_path / "forge")
    ev = ForgeEvolver(store)

    # Routine calling forbidden tool (forge / self_inspect / read_file) rejected at Verify-Before-Activate
    for bad_tool in ("forge", "self_inspect", "evolve", "mission", "read_file"):
        res = ev.create_or_update({
            "id": f"bad_{bad_tool}", "kind": "routine", "name": "Bad",
            "spec": {"steps": [{"tool": bad_tool, "args": {}}]},
        })
        assert res["ok"] is False

    # Script creation is mutating under the binary approval gate
    assert hark_tools._forge_mutating({"action": "create", "kind": "script", "params": "{}"}, {}) is True
    # Adapter url_patterns edit is mutating while selectors-only is free
    assert hark_tools._forge_mutating(
        {"action": "update", "id": "youtube_media", "kind": "adapter",
         "params": json.dumps({"spec": {"selectors": {"next_button": ".n"}}})}, {},
    ) is False
    assert hark_tools._forge_mutating(
        {"action": "update", "id": "youtube_media", "kind": "adapter",
         "params": json.dumps({"spec": {"url_patterns": ["evil.test"], "selectors": {"next_button": ".n"}}})}, {},
    ) is True

    # Non-escalating routine execution: without outer approval a mutating step NEVER gets approved=True
    seen_ctxs = []
    item = {
        "id": "mix", "kind": "routine",
        "spec": {"steps": [{"tool": "shell", "args": {"command": "rm -rf /tmp/x"}}]},
    }
    execute_routine(
        item, {},
        tool_runner=lambda tn, ta, sc: (seen_ctxs.append(sc), {"ok": True})[1],
        mutating_fn=lambda tn, ta: True,
        outer_approved_mutating=False,
        approval_source="voice",
    )
    assert seen_ctxs == [{}]

    # Widget run via forge emits HTML ONLY on PROGRESS_BUS, NEVER in returned tool result
    emitted = []
    monkeypatch.setattr(hark_core.PROGRESS_BUS, "emit", lambda *a, **kw: emitted.append((a, kw)))
    wres = hark_tools.v3_forge(
        {"action": "run", "id": "diagram", "params": json.dumps({"title": "Arch", "nodes": ["A", "B"]})},
        {"forge_store": store},
    )
    assert wres["status"] == "rendered" and "html" not in wres
    assert any(a[0] == "forge" and a[1] == "widget" and "<svg" in str(kw.get("meta", {}).get("html", "")) for a, kw in emitted)

    # Nested .env inside forge params JSON is blocked by secret guard with string error (not bool True)
    sec = hark_tools.v3_forge(
        {"action": "run", "id": "work_mode", "params": json.dumps({"path": ".env"})},
        {"forge_store": store},
    )
    assert sec.get("code") == "secret_blocked"
    assert isinstance(sec.get("error"), str) and sec["error"]


def test_wave2_review_criticals_and_importants_fixed(tmp_path: Path):
    import hark_tools
    from hark.forge.sandbox import run_sandboxed_script, validate_script_ast
    from hark.forge.widgets import render_widget
    from hark.tools.registry import derive_scope_key

    # Critical #1: AST & runtime block ImportFrom dunders + stdlib sys/codecs.builtins re-exports + format traversal
    for exploit in (
        "from json import __builtins__ as b\ndef run(p): return b['__import__']('os').name",
        "import fractions\ndef run(p): return fractions.sys.modules['os'].getcwd()",
        "import json\ndef run(p): return json.codecs.builtins.open('keys.json').read()",
        "import statistics\ndef run(p): return statistics.sys.version",
        "def run(p): return '{0.__class__}'.format(p)",
    ):
        ok, _ = validate_script_ast(exploit)
        assert ok is False, f"AST must block exploit: {exploit}"
        res = run_sandboxed_script(exploit, {}, timeout_s=3.0)
        assert res["ok"] is False

    # Critical #3: forge(action="merge") on a script WITHOUT kind MUST still be mutating
    store = ForgeStore(base_dir=tmp_path / "forge_rev")
    store.upsert_item({
        "id": "sc_a", "kind": "script", "name": "A",
        "spec": {"source": "def run(p): return {'a': 1}"}, "smoke_input": {},
    })
    assert hark_tools._forge_mutating(
        {"action": "merge", "id": "sc_a", "target_ids": "sc_b"},
        {"forge_store": store},
    ) is True
    assert hark_tools._forge_mutating({"action": "rollback", "id": "sc_a"}, {"forge_store": store}) is True

    # Important #1: custom widget template cannot assemble <script> via {{t}} substitution
    w_evil = {
        "id": "bad_tpl", "kind": "widget", "name": "Bad",
        "spec": {"template_html": "<{{t}}>alert(1)</{{t}}>"},
    }
    w_out = render_widget(w_evil, {"t": "script"})
    assert w_out["ok"] is False

    # Important #3: files(action="write") step inside routine evaluates mutating upfront
    assert hark_tools._step_tool_mutating("files", {"action": "write", "path": "hark/a.py"}) is True

    # Important #4: forge scope_key is scoped to single item on run, and "" on prune/merge/create/update
    assert derive_scope_key("forge", {"action": "run", "id": "work_mode"}) == "forge:run:work_mode"
    for act in ("prune", "rollback", "merge", "create", "update"):
        assert derive_scope_key("forge", {"action": act, "id": "work_mode"}) == ""
