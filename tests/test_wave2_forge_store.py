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
