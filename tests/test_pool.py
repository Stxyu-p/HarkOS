"""Tests for hark_pool.py — 10-key rotation, cooldowns, fallback ladder, and web_brief."""

from __future__ import annotations

import json
import pytest


def test_load_pool_keys_reads_json_and_deduplicates(tmp_path, core):
    pool_mod = core._pool()
    keys_file = tmp_path / "keys.json"
    keys_file.write_text(json.dumps({"keys": ["k1", "k2", "k1", ""]}), encoding="utf-8")

    keys = pool_mod.load_pool_keys(fallback_key="k3", pool_path=keys_file)
    assert keys == ["k1", "k2", "k3"]
    assert pool_mod.load_pool_keys(fallback_key="k2", pool_path=keys_file) == ["k1", "k2"]


def test_pool_rotates_on_429_and_falls_back_across_model_ladder(core):
    pool_mod = core._pool()
    pool = pool_mod.KeyPool(keys_loader=lambda: ["key-a", "key-b"])
    attempts: list[tuple[str, str]] = []

    def fake_invoke(key: str, model: str):
        attempts.append((key, model))
        if model == "m1":
            raise pool_mod.PoolError(429, "RESOURCE_EXHAUSTED")
        if key == "key-a":
            raise pool_mod.PoolError(429, "quota on key-a")
        return {"ok": True, "key": key, "model": model}

    used_model, result = pool.call_with_fallback(("m1", "m2"), fake_invoke)
    assert used_model == "m2"
    assert result["key"] == "key-b"
    assert attempts == [("key-a", "m1"), ("key-b", "m1"), ("key-a", "m2"), ("key-b", "m2")]

    # Next call should go straight to sticky key-b on m2 without retrying cooling keys on m1.
    attempts.clear()
    used_model2, result2 = pool.call_with_fallback(("m1", "m2"), fake_invoke)
    assert used_model2 == "m2" and result2["key"] == "key-b"
    assert attempts == [("key-b", "m2")]


def test_a_hung_model_moves_on_instead_of_ending_the_ladder(core):
    pool_mod = core._pool()
    pool = pool_mod.KeyPool(keys_loader=lambda: ["key-a"])
    attempts: list[tuple[str, str]] = []

    def fake_invoke(key: str, model: str):
        attempts.append((key, model))
        if model == "m1":
            raise TimeoutError("The read operation timed out")
        return {"ok": True, "model": model}

    used_model, result = pool.call_with_fallback(("m1", "m2"), fake_invoke)
    assert used_model == "m2" and result["ok"] is True
    assert attempts == [("key-a", "m1"), ("key-a", "m2")]


def test_a_search_quota_429_does_not_block_the_same_model_for_plain_text(core):
    pool_mod = core._pool()
    pool = pool_mod.KeyPool(keys_loader=lambda: ["key-a"])

    def search_invoke(key: str, model: str):
        raise pool_mod.PoolError(429, "search quota exhausted")

    with pytest.raises(pool_mod.PoolError):
        pool.call_with_fallback(("m1",), search_invoke, scope="search")

    def text_invoke(key: str, model: str):
        return {"ok": True}

    assert pool.call_with_fallback(("m1",), text_invoke)[1] == {"ok": True}


def test_live_setup_skips_google_search_on_gemini_3_and_4(home, core):
    setup3, _ = core.build_setup(
        {**core.DEFAULT_SETTINGS, "google_search": True},
        model="gemini-3.8-live", voice="Laomedeia", persona="hermes", context={},
    )
    assert not any("googleSearch" in t for t in setup3["tools"])

    setup4, _ = core.build_setup(
        {**core.DEFAULT_SETTINGS, "google_search": True},
        model="gemini-4-live", voice="Laomedeia", persona="hermes", context={},
    )
    assert not any("googleSearch" in t for t in setup4["tools"])

    setup25, _ = core.build_setup(
        {**core.DEFAULT_SETTINGS, "google_search": True},
        model="gemini-2.5-flash-native-audio-latest", voice="Laomedeia", persona="hermes", context={},
    )
    assert any("googleSearch" in t for t in setup25["tools"])


def test_ask_web_searches_and_summarises_direct_urls(home, core, monkeypatch):
    pool_mod = core._pool()
    tools_mod = core._tools()
    seen: dict = {}

    def fake_generate(prompt, **kwargs):
        seen["prompt"] = prompt
        seen.update(kwargs)
        return {
            "model": "gemini-2.5-flash-lite",
            "text": "Today in Bangkok it is 32 degrees and partly cloudy.",
            "sources": ["Thai Meteorological Department"],
        }

    monkeypatch.setattr(pool_mod, "generate_text", fake_generate)
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "google_search": True})

    # Search mode uses SEARCH_LADDER + google_search=True
    res = core.run_server_tool("ask_web", {"query": "อากาศกรุงเทพวันนี้"})
    assert "32 degrees" in res["answer"]
    assert res["sources"] == ["Thai Meteorological Department"]
    assert seen["google_search"] is True
    assert seen["models"] == pool_mod.SEARCH_LADDER

    # Direct URL mode fetches page and uses FAST_TEXT_LADDER
    monkeypatch.setattr(tools_mod, "_fetch_url_text", lambda url: ("Release Notes", "Version 2.0 adds voice mode."))
    res_url = core.run_server_tool("ask_web", {"query": "What is new?", "url": "https://example.com/notes"})
    assert res_url["sources"] == ["Release Notes"]
    assert seen["google_search"] is False
    assert seen["models"] == pool_mod.FAST_TEXT_LADDER


def test_ask_web_falls_back_to_search_snippets_when_grounding_is_gone(home, core, monkeypatch):
    pool_mod = core._pool()
    tools_mod = core._tools()
    seen: dict = {}

    def fake_generate(prompt, **kwargs):
        seen.update(kwargs)
        if kwargs.get("google_search"):
            raise RuntimeError('{"error": {"code": 429, "message": "You exceeded your current quota"}}')
        seen["prompt"] = prompt
        return {"model": "gemini-3.5-flash-lite", "text": "Thailand has about 71 million people."}

    monkeypatch.setattr(pool_mod, "generate_text", fake_generate)
    monkeypatch.setattr(tools_mod, "_search_snippets", lambda q, limit=6: [
        {"title": "Thailand Population", "url": "https://example.com/th", "snippet": "about 71 million"},
    ])

    res = core.run_server_tool("ask_web", {"query": "population of Thailand"})
    assert res["via"] == "search"
    assert res["answer"] == "Thailand has about 71 million people."
    assert res["sources"] == ["https://example.com/th"]
    assert seen["google_search"] is False and seen["models"] == pool_mod.FAST_TEXT_LADDER
    assert "about 71 million" in seen["prompt"] and "population of Thailand" in seen["prompt"]


def test_the_search_ladder_only_names_models_that_still_answer(home, core):
    retired = {"gemini-2.5-flash-lite", "gemini-2.5-flash"}
    assert not retired & set(core._pool().SEARCH_LADDER)


def test_condense_carry_over_summarises_long_transcripts_and_falls_back(home, core, monkeypatch):
    pool_mod = core._pool()

    # Short carry_over passes through without touching the pool
    short = "User: hi\nAssistant: hello"
    assert core._condense_carry_over(short) == "User: hi Assistant: hello"

    # Long carry_over (>1200 chars) compresses to <=8 lines via FAST_TEXT_LADDER
    long_text = " ".join(f"Turn {i}: discussed architecture and tools." for i in range(80))
    monkeypatch.setattr(
        pool_mod,
        "generate_text",
        lambda prompt, **kw: {"model": "gemini-3.5-flash-lite", "text": "\n".join(f"- Point {i}" for i in range(12))},
    )
    condensed = core._condense_carry_over(long_text)
    assert len(condensed.splitlines()) == 8
    assert "- Point 0" in condensed and "- Point 7" in condensed

    # If the pool fails, falls back safely to the tail without crashing reconnect
    def boom(*a, **kw):
        raise pool_mod.PoolError(429, "cooling")

    monkeypatch.setattr(pool_mod, "generate_text", boom)
    fallback = core._condense_carry_over(long_text)
    assert len(fallback) == 1500
    assert fallback.endswith("tools.")

