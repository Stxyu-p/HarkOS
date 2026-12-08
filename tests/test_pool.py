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



def test_fetch_url_rejects_private_and_loopback_destinations(monkeypatch):
    import hark_tools

    for url in (
        "http://127.0.0.1/admin",
        "http://10.0.0.8/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost/",
    ):
        try:
            hark_tools._validate_public_fetch_url(url)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Private destination was accepted: {url}")


def test_fetch_url_resolves_public_hosts_and_rejects_private_dns(monkeypatch):
    import socket
    import hark_tools

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    assert hark_tools._validate_public_fetch_url("https://example.com/path") == "https://example.com/path"

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))])
    try:
        hark_tools._validate_public_fetch_url("https://rebind.example/path")
    except ValueError:
        pass
    else:
        raise AssertionError("A hostname resolving to loopback was accepted")


def test_fetch_url_rejects_credentials_and_nonstandard_ports():
    import hark_tools

    for url in ("https://user:pass@example.com/", "https://example.com:8443/"):
        try:
            hark_tools._validate_public_fetch_url(url)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Unsafe URL was accepted: {url}")


def test_fetch_redirect_rejects_private_network_target(monkeypatch):
    import socket
    import urllib.request
    import hark_tools

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))])
    handler = hark_tools._PublicFetchRedirectHandler({})
    request = urllib.request.Request("https://example.com/start")
    try:
        handler.redirect_request(request, None, 302, "Found", {}, "http://internal.example/admin")
    except ValueError as exc:
        assert "private network" in str(exc).lower() or "local" in str(exc).lower()
    else:
        raise AssertionError("Redirect to a private network destination was accepted")


def test_fetch_resolves_once_and_returns_pinned_ip(monkeypatch):
    import socket
    import hark_tools

    calls = []
    def fake_resolve(host, port, **kwargs):
        calls.append((host, port))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.35", port)),
        ]
    monkeypatch.setattr(socket, "getaddrinfo", fake_resolve)
    resolved = hark_tools._resolve_public_fetch_target("https://example.com/article")
    assert resolved == ("https://example.com/article", "example.com", 443, "93.184.216.34")
    assert calls == [("example.com", 443)]


def test_fetch_rejects_mixed_public_and_private_dns_answers(monkeypatch):
    import socket
    import hark_tools

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.8", 443)),
    ])
    with pytest.raises(ValueError, match="private network"):
        hark_tools._resolve_public_fetch_target("https://mixed-dns.example/")


def test_pinned_http_connection_connects_to_validated_ip(monkeypatch):
    import hark_tools

    calls = []
    class FakeSocket:
        pass
    fake_socket = FakeSocket()
    monkeypatch.setattr(hark_tools.socket, "create_connection", lambda address, timeout, source: calls.append((address, timeout, source)) or fake_socket)
    conn = hark_tools._PinnedHTTPConnection("example.com", timeout=7, pinned_ip="93.184.216.34")
    conn.connect()
    assert calls == [(("93.184.216.34", 80), 7, None)]
    assert conn.sock is fake_socket


def test_pinned_https_preserves_hostname_for_tls_sni(monkeypatch):
    import hark_tools

    calls = []
    class FakeSocket:
        pass
    class FakeContext:
        def wrap_socket(self, sock, server_hostname):
            calls.append((sock, server_hostname))
            return "tls-socket"
    raw_socket = FakeSocket()
    monkeypatch.setattr(hark_tools.socket, "create_connection", lambda *a, **k: raw_socket)
    conn = hark_tools._PinnedHTTPSConnection(
        "example.com", timeout=7, pinned_ip="93.184.216.34", context=FakeContext(),
    )
    conn.connect()
    assert calls == [(raw_socket, "example.com")]
    assert conn.sock == "tls-socket"


def test_fetch_opener_disables_environment_proxies(monkeypatch):
    import hark_tools
    captured = {}
    class Response:
        headers = {"Content-Type": "text/plain"}
        def geturl(self): return "https://example.com/file.txt"
        def read(self, size): return b"hello"
        def __enter__(self): return self
        def __exit__(self, *args): return False
    class Opener:
        def open(self, request, timeout):
            captured["url"] = request.full_url
            return Response()
    def build_opener(*handlers):
        captured["handlers"] = handlers
        return Opener()
    monkeypatch.setattr(hark_tools.urllib.request, "build_opener", build_opener)
    monkeypatch.setattr(hark_tools, "_resolve_public_fetch_target", lambda url: (url, "example.com", 443, "93.184.216.34"))
    assert hark_tools._fetch_url_text("https://example.com/file.txt") == ("file.txt", "hello")
    assert any(isinstance(handler, hark_tools.urllib.request.ProxyHandler) and handler.proxies == {} for handler in captured["handlers"])
    assert any(isinstance(handler, hark_tools._PinnedHTTPSHandler) for handler in captured["handlers"])


def test_ask_web_reports_search_fallback_failure_alongside_grounding_failure(home, core, monkeypatch):
    pool_mod = core._pool()
    tools_mod = core._tools()

    def fail_grounding(prompt, **kwargs):
        raise RuntimeError("grounding quota exhausted: 429")

    def fail_search(query, limit=6):
        raise OSError("DuckDuckGo connection reset")

    monkeypatch.setattr(pool_mod, "generate_text", fail_grounding)
    monkeypatch.setattr(tools_mod, "_search_snippets", fail_search)

    result = core.run_server_tool("ask_web", {"query": "reliability test"})

    assert "DuckDuckGo connection reset" in result["error"]
    assert "grounding quota exhausted: 429" in result["error"]
