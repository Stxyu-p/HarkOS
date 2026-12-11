"""A3 (Task 9): voice access to the dictate history + dictionary.

Backend already exists: ``DictateEngine.search_history`` and
``DictateDictionary`` (load/add_term) are exposed over HTTP at
``/dictate/history`` and ``/dictate/dictionary``. The missing surface is the
voice model tool: a ``dictate`` ToolSpec advertising history search and
dictionary teach/list/remove actions, routed through the real engine the
same way the HTTP routes do.

Tiers follow the plan/voice rules: reads are Tier 0; teaching or removing a
dictionary term mutates persistent state, so they must resolve to Tier 2
(confirm first) -- never silent, never click-only. Invalid input must come
back as a tool error the model can report, not a crash.
"""
from __future__ import annotations

import json

import pytest

from hark.agent.dictate import VALID_MODES as DICTATE_MODES


def _approved():
    # Host-supplied approval context (the pipeline only trusts ctx, never tool args).
    # Tier 2 accepts voice approval; the tool's own tier fn still caps it at 2.
    return {"approved": True, "approval_source": "voice"}


def _seed_history(core, rows):
    eng = core.get_dictate_engine()
    eng.history_path.parent.mkdir(parents=True, exist_ok=True)
    with eng.history_path.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return eng


# ── catalog ───────────────────────────────────────────────────────────────────

def test_dictate_tool_advertised_in_live_catalog(home, core):
    settings = {**core.load_settings(), "browser_tools": True, "screen_look": True}
    cat = core.tool_catalog(settings)
    decls = {t["declaration"]["name"]: t["declaration"] for t in cat}
    assert "dictate" in decls, sorted(decls)
    props = decls["dictate"]["parameters"]["properties"]
    actions = set(props["action"].get("enum") or [])
    assert {"history", "dictionary_add", "dictionary_list", "dictionary_remove"} <= actions
    assert {"query", "spoken", "canonical"} <= set(props)


def test_dictate_actions_cover_real_history_modes(home, core):
    settings = {**core.load_settings(), "browser_tools": True, "screen_look": True}
    decls = {t["declaration"]["name"]: t["declaration"] for t in core.tool_catalog(settings)}
    mode_enum = set(decls["dictate"]["parameters"]["properties"]["mode"].get("enum") or [])
    assert mode_enum == set(DICTATE_MODES)


def test_catalog_size_cap_still_holds_with_dictate(home, core):
    settings = {**core.load_settings(), "browser_tools": True, "screen_look": True}
    cat = core.tool_catalog(settings)
    names = [t["declaration"]["name"] for t in cat]
    # Hidden legacy aliases must stay hidden (A3 adds exactly one visible tool).
    for hidden in (
        "read_file", "grep_project", "edit_line", "undo_edit",
        "desktop_open", "media_control", "desktop_context", "system_check", "evolve",
    ):
        assert hidden not in names
    total_chars = sum(len(json.dumps(t["declaration"], ensure_ascii=False)) for t in cat)
    assert total_chars <= 9000, f"Schema chars {total_chars} exceeded Wave 2 9,000-char cap"


# ── history search (Tier 0 read) ──────────────────────────────────────────────

def test_voice_history_search_returns_recent_rows(home, core):
    _seed_history(core, [
        {"final_text": "เขียนอีเมลถึงลูกค้า", "raw_text": "เขียนอีเมลถึงลูกค้า", "mode": "smart"},
        {"final_text": "สรุปยอดขายเดือนนี้", "raw_text": "สรุปยอดขายเดือนนี้", "mode": "rewrite"},
    ])
    out = core.run_server_tool("dictate", {"action": "history", "query": "อีเมล"}, {})
    assert "error" not in out, out
    items = out.get("items") or []
    assert items and "อีเมล" in items[0].get("final_text", "")
    assert out.get("count") == len(items)


def test_voice_history_without_query_returns_latest_first(home, core):
    _seed_history(core, [
        {"final_text": "แรก", "raw_text": "แรก", "mode": "smart"},
        {"final_text": "หลังสุด", "raw_text": "หลังสุด", "mode": "smart"},
    ])
    out = core.run_server_tool("dictate", {"action": "history"}, {})
    assert "error" not in out, out
    assert out["items"][0]["final_text"] == "หลังสุด"


def test_voice_history_mode_filter_delegates_to_engine(home, core):
    _seed_history(core, [
        {"final_text": "โหมดสมาร์ท", "raw_text": "โหมดสมาร์ท", "mode": "smart"},
        {"final_text": "โหมดแปล", "raw_text": "โหมดแปล", "mode": "translate_en"},
    ])
    out = core.run_server_tool("dictate", {"action": "history", "mode": "translate_en"}, {})
    assert "error" not in out, out
    assert [i["final_text"] for i in out["items"]] == ["โหมดแปล"]


def test_voice_history_empty_is_empty_not_error(home, core):
    out = core.run_server_tool("dictate", {"action": "history"}, {})
    assert out.get("items") == []
    assert "error" not in out


# ── dictionary teach / list / remove ─────────────────────────────────────────

def test_voice_dictionary_add_teaches_term(home, core):
    out = core.run_server_tool(
        "dictate",
        {"action": "dictionary_add", "spoken": "ไพฑูรย์", "canonical": "Phaitoon"},
        _approved(),
    )
    assert "error" not in out, out
    assert out.get("status") == "added"
    eng = core.get_dictate_engine()
    data = eng.dictionary.load()
    assert data["phonetic_map"].get("ไพฑูรย์") == "Phaitoon"
    assert "Phaitoon" in data["terms"]
    # The persisted term must actually apply to future dictated text.
    assert eng.dictionary.apply("โทรหาไพฑูรย์หน่อย") == "โทรหาPhaitoonหน่อย"


def test_voice_dictionary_list_returns_current_terms(home, core):
    eng = core.get_dictate_engine()
    eng.dictionary.add_term("ลักษ์", "Lak")
    out = core.run_server_tool("dictate", {"action": "dictionary_list"}, {})
    assert "error" not in out, out
    assert out.get("phonetic_map", {}).get("ลักษ์") == "Lak"


def test_voice_dictionary_remove_deletes_term(home, core):
    eng = core.get_dictate_engine()
    eng.dictionary.add_term("โซ่ทอง", "Sothong")
    out = core.run_server_tool(
        "dictate", {"action": "dictionary_remove", "spoken": "โซ่ทอง"}, _approved())
    assert "error" not in out, out
    assert out.get("status") == "removed"
    assert "โซ่ทอง" not in eng.dictionary.load().get("phonetic_map", {})


def test_voice_dictionary_remove_missing_term_is_tool_error(home, core):
    out = core.run_server_tool(
        "dictate", {"action": "dictionary_remove", "spoken": "ไม่มีคำนี้"}, _approved())
    assert "error" in out
    assert "ไม่มีคำนี้" in out["error"]


def test_voice_dictionary_add_unapproved_parks_for_confirmation(home, core):
    # Mutating must park, not mutate, when no approval context is supplied.
    out = core.run_server_tool(
        "dictate",
        {"action": "dictionary_add", "spoken": "ไพฑูรย์", "canonical": "Phaitoon"},
        {},
    )
    assert out.get("status") == "needs_approval"
    assert out.get("mutating") is True
    assert "ไพฑูรย์" not in core.get_dictate_engine().dictionary.load().get("phonetic_map", {})


@pytest.mark.parametrize(
    "args",
    [
        {"action": "dictionary_add", "spoken": "ก"},          # canonical missing
        {"action": "dictionary_add", "canonical": "K"},       # spoken missing
        {"action": "dictionary_add", "spoken": "  ", "canonical": "K"},
        {"action": "dictionary_remove"},                      # spoken missing
        {"action": "explode"},                                # unknown action
    ],
)
def test_voice_dictate_invalid_input_is_tool_error_not_crash(home, core, args):
    out = core.run_server_tool("dictate", args, _approved())
    assert "error" in out
    assert out["error"]


# ── mutating: reads free, mutations confirm-first ───────────────────────────────

def test_dictate_mutating_reads_free_writes_confirm_first(home, core):
    from hark_tools import _dictate_mutating

    assert _dictate_mutating({"action": "history"}, {}) is False
    assert _dictate_mutating({"action": "history", "query": "x"}, {}) is False
    assert _dictate_mutating({"action": "dictionary_list"}, {}) is False
    assert _dictate_mutating(
        {"action": "dictionary_add", "spoken": "a", "canonical": "b"}, {}) is True
    assert _dictate_mutating({"action": "dictionary_remove", "spoken": "a"}, {}) is True
    assert _dictate_mutating({"action": "explode"}, {}) is False


# ── setting gate: the tool can be turned off like the others ─────────────────

def test_dictate_tool_respects_its_setting(home, core):
    # run_server_tool loads settings itself, so flip the persisted switch.
    home.write(json.dumps({"dictate_voice": False}))
    settings = core.load_settings()
    assert settings.get("dictate_voice") is False
    names = [t["declaration"]["name"] for t in core.tool_catalog(settings)]
    assert "dictate" not in names
    out = core.run_server_tool("dictate", {"action": "history"}, {})
    assert "error" in out


# ── policy: the voice model is told how to use it ────────────────────────────

def test_system_policy_mentions_dictate_voice(home, core):
    text = core.build_system_instruction(core.load_settings(), persona="concise", context={})
    assert "dictate" in text
    assert "history" in text or "dictionary" in text


# ── live HTTP proof: /status carries the switch, session-gated history works ─

def test_live_http_dictate_history_via_session(home, core, serve_app):
    import hark_serve

    client = serve_app(hark_serve)
    page = client.get("/")
    assert page.status_code == 200, page.text
    assert "hark_ui_session=" in " ".join(
        f"{k}: {v}" for k, v in page.headers.items())

    status = client.get("/api/plugins/hark/status")
    assert status.status_code == 200, status.text
    assert status.json()["settings"].get("dictate_voice") is True

    _seed_history(core, [{
        "final_text": "ประชุมทีมตอนเก้าโมง",
        "raw_text": "ประชุมทีมตอนเก้าโมง",
        "mode": "smart",
    }])
    searched = client.get("/api/plugins/hark/dictate/history?q=" + "%E0%B8%9B%E0%B8%A3%E0%B8%B0%E0%B8%8A%E0%B8%B8%E0%B8%A1")
    assert searched.status_code == 200, searched.text
    body = searched.json()
    assert body.get("ok") is True, body
    assert any(
        "ประชุม" in (item.get("final_text") or item.get("raw_text") or "")
        for item in body.get("items", [])), body


def test_get_dictate_engine_translate_and_rewrite_use_brain(home, core, monkeypatch):
    calls = []

    class FakeBrain:
        def __init__(self):
            self.config = type("Cfg", (), {"api_key": "fake-key", "base_url": ""})()

        def chat(self, messages, system="", max_tokens=0):
            calls.append({"messages": messages, "system": system})
            return {"text": "Hello from fake brain"}

    monkeypatch.setattr(core, "get_brain_client", lambda *a, **k: FakeBrain())
    eng = core.get_dictate_engine()

    # Smart mode stays fast and deterministic (does not invoke LLM)
    r_smart = eng.process_text("เอ่อ ทดสอบ", mode="smart")
    assert r_smart["final_text"] == "ทดสอบ"
    assert calls == []

    # translate_en mode delegates through wired _llm_fn -> get_brain_client()
    r_en = eng.process_text("สวัสดี", mode="translate_en")
    assert r_en["final_text"] == "Hello from fake brain"
    assert len(calls) == 1

