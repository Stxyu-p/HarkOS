"""Wave 2 Task 5 tests: SmartRouter (gemini-decision-1), Deep Think Voice & App-Aware Manifest."""

from __future__ import annotations

from pathlib import Path

import hark_core
from hark.llm.router import SmartRouter
from hark.tools.self_inspect import MAX_MANIFEST_CHARS, build_live_self_manifest


def test_smart_router_mutating_clicks_fail_closed_on_error():
    called = {"n": 0}

    def fake_decision(text, questions):
        called["n"] += 1
        return {"risk": {"value": "safe_read"}}

    router = SmartRouter(decision_fn=fake_decision)
    # Destructive & outbound clicks are mutating and NEVER downgrade, even if LLM says safe_read
    assert router.classify_browser_click("Delete account") is True
    assert router.classify_browser_click("Send message") is True
    assert called["n"] == 0

    # Empty or generic labels stay deterministic mutating without calling LLM
    assert router.classify_browser_click("") is True
    assert router.classify_browser_click("Control 0") is True
    assert called["n"] == 0

    # Benign nav is free deterministically
    assert router.classify_browser_click("Next chapter") is False
    assert called["n"] == 0

    # Ambiguous label consults decision_fn -> safe_read => free
    assert router.classify_browser_click("Release notes v2") is False
    assert called["n"] == 1

    # Broken/timeout decision_fn fails closed to mutating
    broken = SmartRouter(decision_fn=lambda *a: (_ for _ in ()).throw(TimeoutError("1.8s")))
    assert broken.classify_browser_click("Release notes v2") is True


def test_smart_router_widget_selection_respects_mode():
    router = SmartRouter(decision_fn=lambda *a: {"widget": {"value": "diagram"}})
    assert router.select_widget("compare Option A vs Option B", mode="off") is None
    assert router.select_widget("hello how are you", mode="on_demand") is None
    assert router.select_widget("ช่วยวาดแผนภาพสถาปัตยกรรมให้หน่อย", mode="on_demand") == "diagram"
    assert router.select_widget("เปรียบเทียบ Go vs Rust", mode="smart_auto") == "compare_table"
    assert router.select_widget("explain quantum entanglement", mode="smart_auto", use_llm=True) == "diagram"


def test_deep_think_voice_preserves_base_model_in_create_session(home, monkeypatch):
    monkeypatch.setattr(hark_core, "resolve_api_key", lambda: ("AIzaTestKey1234567890", "env"))
    monkeypatch.setattr(hark_core, "_google_request", lambda url, key, body=None: {"name": "tok-dt"})
    hark_core.save_settings({"model": "gemini-4-live", "deep_think_voice": True})

    sess = hark_core.create_session({})
    assert sess["model"] == "gemini-3.8-live-extended-thinking"
    # Base model setting remains untouched
    assert hark_core.load_settings()["model"] == "gemini-4-live"

    # Explicit deep_think=False returns to base model
    sess2 = hark_core.create_session({"deep_think": False})
    assert sess2["model"] == "gemini-4-live"


def test_app_aware_manifest_fits_within_880_chars(tmp_path: Path):
    (tmp_path / "hark").mkdir()
    text = build_live_self_manifest(
        {"persona": "mika", "primary_language": "th", "brain_mode": "gemini"},
        workspace_root=tmp_path,
        pool_summary={"available": 10, "keys": 10},
        active_app="Code.exe hark - Visual Studio Code",
        forge_count=10,
    )
    assert len(text) <= MAX_MANIFEST_CHARS
    assert "Focus: coding" in text
    assert "Forge: 10 items" in text
