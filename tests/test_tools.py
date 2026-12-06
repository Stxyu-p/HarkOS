"""Tests for hark_tools.py — declarative ToolRegistry and Universal Desktop Tools."""

from __future__ import annotations

import pytest


def test_universal_desktop_tools_in_catalog_and_routes_with_labels_and_async(home, core):
    _, routes = core.build_setup(
        {**core.DEFAULT_SETTINGS, "desktop_tools": True, "google_search": True},
        model="gemini-3.8-live", voice="Laomedeia", persona="hermes", context={},
    )
    by_name = {r["name"]: r for r in routes}
    for name in ("desktop_open", "media_control", "read_aloud", "desktop_context", "set_timer", "ask_web"):
        assert name in by_name
        assert by_name[name]["where"] == "server"
        assert by_name[name]["label"]

    assert by_name["desktop_open"].get("async") is True
    assert by_name["read_aloud"].get("async") is True
    assert by_name["ask_web"].get("async") is True
    assert not by_name["media_control"].get("async")
    assert not by_name["desktop_context"].get("async")

    off_names = {t["declaration"]["name"] for t in core.tool_catalog({**core.DEFAULT_SETTINGS, "desktop_tools": False})}
    assert not {"desktop_open", "media_control", "read_aloud", "desktop_context", "set_timer"} & off_names


def test_desktop_tools_toggle_enforced_on_dispatch(home, core, monkeypatch):
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": False})
    res = core.run_server_tool("desktop_open", {"target": "https://example.com"})
    assert "turned off" in res["error"]


def test_desktop_open_routes_apps_music_urls_and_searches(home, core, monkeypatch):
    tools = core._tools()
    opened: list[str] = []
    launched: list[str] = []
    monkeypatch.setattr(tools, "_open_browser_url", lambda url: (opened.append(url), True)[1])
    monkeypatch.setattr(tools, "_launch_app", lambda app_id: (launched.append(app_id), app_id)[1])
    monkeypatch.setattr(tools, "_resolve_youtube_video_id", lambda q: "dQw4w9WgXcQ" if "rick" in q else None)
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True})

    # Auto-detect Thai app alias
    r_app = core.run_server_tool("desktop_open", {"target": "สปอติฟาย"})
    assert r_app == {"status": "opened", "kind": "app", "app": "spotify", "target": "spotify"}

    # Explicit unsafe app refused
    err_app = core.run_server_tool("desktop_open", {"target": "powershell", "kind": "app"})
    assert "not in the safe desktop app list" in err_app["error"]

    # Auto-detect URL (auto-adds https://)
    r_url = core.run_server_tool("desktop_open", {"target": "example.com/page"})
    assert r_url["kind"] == "url" and r_url["url"] == "https://example.com/page"

    # Dangerous URL schemes refused
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "ftp://example.com"):
        err = core.run_server_tool("desktop_open", {"target": bad, "kind": "url"})
        assert "Only http:// and https://" in err["error"]

    # Direct music playback on YouTube (top videoId) and fallback search + Spotify
    r_yt = core.run_server_tool("desktop_open", {"target": "rick astley", "kind": "music"})
    assert r_yt["status"] == "playing" and r_yt["url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    r_yt_fb = core.run_server_tool("desktop_open", {"target": "rare song", "kind": "music"})
    assert r_yt_fb["status"] == "search" and "youtube.com/results?search_query=rare+song" in r_yt_fb["url"]

    r_sp = core.run_server_tool("desktop_open", {"target": "polycat", "kind": "music", "site": "spotify"})
    assert r_sp["site"] == "spotify" and "open.spotify.com/search/polycat" in r_sp["url"]

    assert launched == ["spotify"]
    assert len(opened) == 4


def test_media_control_dispatches_and_validates(home, core, monkeypatch):
    tools = core._tools()
    sent: list[tuple[str, int]] = []
    monkeypatch.setattr(tools, "_send_media_key", lambda action, steps=1: sent.append((action, steps)))
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True})

    r1 = core.run_server_tool("media_control", {"action": "play_pause"})
    assert r1 == {"status": "ok", "action": "play_pause", "steps": 1}

    r2 = core.run_server_tool("media_control", {"action": "volume_up", "steps": 4})
    assert r2 == {"status": "ok", "action": "volume_up", "steps": 4}

    err = core.run_server_tool("media_control", {"action": "explode"})
    assert "Unknown action" in err["error"]
    assert sent == [("play_pause", 1), ("volume_up", 4)]


def test_read_aloud_supports_files_html_clipboard_summary_and_persistent_bookmarks(home, core, monkeypatch):
    tools = core._tools()
    root = home.path / "novels"
    root.mkdir(parents=True, exist_ok=True)
    (root / "chapter1.txt").write_text(("Paragraph one of the Thai novel. " * 25) + "\n" + ("Paragraph two continues here. " * 25), encoding="utf-8")
    (root / "web.html").write_text("<html><head><title>Ep 1</title><style>body{color:red}</style></head>"
                                   "<body><script>evil()</script><p>Hello reader.</p><p>Second line.</p></body></html>",
                                   encoding="utf-8")

    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True, "project_root": str(root)})

    # Local file chunking + persistent bookmark across restart
    first = core.run_server_tool("read_aloud", {"source": "chapter1.txt", "chars": 400})
    assert first["status"] == "reading" and first["chunk"] == 1 and first["total_chunks"] >= 2
    nxt = core.run_server_tool("read_aloud", {"action": "next"})
    assert nxt["chunk"] == 2

    with tools._READER_LOCK:
        tools._READER_STATE.clear()
    resumed = core.run_server_tool("read_aloud", {"action": "resume"})
    assert resumed["status"] == "reading" and resumed["chunk"] == 2 and resumed["title"] == "chapter1.txt"

    lib = core.run_server_tool("read_aloud", {"action": "list"})
    assert lib["status"] == "library" and lib["last"] == "chapter1.txt"
    assert set(lib["files"]) == {"chapter1.txt", "web.html"}

    # HTML stripping
    html_res = core.run_server_tool("read_aloud", {"source": "web.html"})
    assert html_res["title"] == "Ep 1" and "Hello reader." in html_res["text"] and "evil()" not in html_res["text"]

    # Clipboard reading (verbatim + secret blocked)
    monkeypatch.setattr(tools, "_get_clipboard_text", lambda: "Long article copied from browser.")
    clip_res = core.run_server_tool("read_aloud", {"source": "clipboard"})
    assert clip_res["status"] == "reading" and clip_res["title"] == "Clipboard" and "Long article" in clip_res["text"]

    # Summary mode calls _summarise_for_reading
    monkeypatch.setattr(tools, "_summarise_for_reading", lambda text, title: "Short spoken summary.")
    sum_res = core.run_server_tool("read_aloud", {"source": "chapter1.txt", "mode": "summary"})
    assert sum_res["mode"] == "summary" and sum_res["text"] == "Short spoken summary."

    # Path traversal and hidden files blocked
    blocked = core.run_server_tool("read_aloud", {"source": "../secret.txt"})["error"]
    assert "outside the project" in blocked or "Blocked by" in blocked, blocked
    hidden = core.run_server_tool("read_aloud", {"source": ".env"})["error"]
    assert "Hidden" in hidden or "Blocked by" in hidden, hidden


def test_read_aloud_resumes_a_book_by_the_name_the_user_says(home, core, monkeypatch):
    tools = core._tools()
    root = home.path / "novels"
    root.mkdir(parents=True, exist_ok=True)
    (root / "web.html").write_text("<html><head><title>Ep 1</title></head>"
                                   "<body><p>Hello reader.</p></body></html>", encoding="utf-8")
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True, "project_root": str(root)})

    core.run_server_tool("read_aloud", {"source": "web.html"})
    with tools._READER_LOCK:
        tools._READER_STATE.clear()

    resumed = core.run_server_tool("read_aloud", {"source": "Ep 1"})
    assert resumed["status"] == "reading" and resumed["title"] == "Ep 1"

    missing = core.run_server_tool("read_aloud", {"source": "nothing-here.txt"})
    assert "error" in missing and "action='list'" in missing["note"]


def test_desktop_context_and_local_timer(home, core, monkeypatch):
    tools = core._tools()
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True})
    monkeypatch.setattr(tools, "_get_active_window_title", lambda: "hark_tools.py - VS Code")
    monkeypatch.setattr(tools, "_get_clipboard_text", lambda: "Meeting at 3pm with team")

    # Unified 'all' context in one call
    ctx = core.run_server_tool("desktop_context", {})
    assert ctx["status"] == "ok"
    assert ctx["window"] == "hark_tools.py - VS Code"
    assert "Meeting at 3pm" in ctx["clipboard_preview"]
    assert ctx["time"]

    # Secret in clipboard is redacted in 'all' and refused in 'clipboard'
    monkeypatch.setattr(tools, "_get_clipboard_text", lambda: "AIzaSyD12345678901234567890123456789012345")
    assert core.run_server_tool("desktop_context", {})["clipboard_preview"] == "[redacted secret]"
    assert core.run_server_tool("desktop_context", {"what": "clipboard"}).get("refused") is True

    # UI Accessibility Tree (what='ui')
    monkeypatch.setattr(tools, "_get_active_ui_tree", lambda limit=40: {
        "window": "Spotify", "elements": [{"role": "Button", "name": "Play"}, {"role": "Text", "name": "Lofi Beats"}], "count": 2
    })
    ui = core.run_server_tool("desktop_context", {"what": "ui", "limit": 20})
    assert ui["status"] == "ok" and ui["window"] == "Spotify" and ui["count"] == 2
    assert ui["elements"][0] == {"role": "Button", "name": "Play"}

    # Local timer set -> list -> cancel
    monkeypatch.setattr(tools, "_notify_timer", lambda label: None)
    t_set = core.run_server_tool("set_timer", {"minutes": 10, "label": "Standup"})
    assert t_set["status"] == "set" and t_set["seconds"] == 600
    t_list = core.run_server_tool("set_timer", {"action": "list"})
    assert any(t["id"] == t_set["id"] and t["label"] == "Standup" for t in t_list["timers"])
    t_cancel = core.run_server_tool("set_timer", {"action": "cancel", "timer_id": t_set["id"]})
    assert t_cancel["status"] == "cancelled"
