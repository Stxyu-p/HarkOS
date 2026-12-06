"""YouTube resolution + desktop_open(kind='music') must actually play, not silently open a search page."""

from __future__ import annotations

import io
import json


def _payload(*ids):
    """A trimmed InnerTube response shaped like the real one: videoRenderers nested in sections."""
    contents = []
    for vid in ids:
        contents.append({"videoRenderer": {"videoId": vid, "title": {"runs": [{"text": "t"}]}}})
    return {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": {
        "contents": [{"itemSectionRenderer": {"contents": contents}}]}}}}}


def test_resolve_youtube_video_id_reads_innertube(monkeypatch):
    import hark_tools as t

    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["body"] = json.loads(req.data.decode())
        return io.BytesIO(json.dumps(_payload("JGwWNGJdvx8", "aaaaaaaaaaa")).encode())

    monkeypatch.setattr(t.urllib.request, "urlopen", fake_urlopen)
    assert t._resolve_youtube_video_id("Shape of You") == "JGwWNGJdvx8"
    assert "youtubei/v1/search" in seen["url"]
    assert seen["body"]["query"] == "Shape of You"


def test_resolve_youtube_video_id_ignores_malformed_ids(monkeypatch):
    import hark_tools as t

    bad = {"contents": [{"videoRenderer": {"videoId": "too-short"}},
                        {"videoRenderer": {"videoId": "bbbbbbbbbbb"}}]}
    monkeypatch.setattr(t.urllib.request, "urlopen",
                        lambda req, timeout=0: io.BytesIO(json.dumps(bad).encode()))
    assert t._resolve_youtube_video_id("x") == "bbbbbbbbbbb"


def test_resolve_returns_none_on_network_failure(monkeypatch):
    import hark_tools as t

    def boom(req, timeout=0):
        raise OSError("no network")

    monkeypatch.setattr(t.urllib.request, "urlopen", boom)
    assert t._resolve_youtube_video_id("x") is None


def test_play_music_opens_watch_url_when_found(monkeypatch):
    import hark_tools as t

    monkeypatch.setattr(t, "_resolve_youtube_video_id", lambda q: "JGwWNGJdvx8")
    opened = []
    monkeypatch.setattr(t, "_open_browser_url", lambda url: (opened.append(url), True)[1])

    res = t.desktop_open({"kind": "music", "target": "Shape of You"})
    assert res["status"] == "playing"
    assert opened == ["https://www.youtube.com/watch?v=JGwWNGJdvx8"]


def test_play_music_falls_back_to_search_only_when_nothing_resolves(monkeypatch):
    import hark_tools as t

    monkeypatch.setattr(t, "_resolve_youtube_video_id", lambda q: None)
    monkeypatch.setattr(t, "_open_browser_url", lambda url: True)

    res = t.desktop_open({"kind": "music", "target": "zzz no such song"})
    assert res["status"] == "search" and "results?search_query=" in res["url"]


def test_desktop_open_music_reports_playing(monkeypatch):
    import hark_tools as t

    monkeypatch.setattr(t, "_resolve_youtube_video_id", lambda q: "JGwWNGJdvx8")
    monkeypatch.setattr(t, "_open_browser_url", lambda url: True)

    res = t.desktop_open({"kind": "music", "target": "Shape of You"})
    assert res["status"] == "playing" and res["url"].endswith("v=JGwWNGJdvx8")
