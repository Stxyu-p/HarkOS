"""HarkOS display-brand contract: shipped UI shows HarkOS, never bare 'Hark'.

Code identifiers, API paths and data dirs stay 'hark' on purpose (pilot
scope: display-only). This test pins only what a user reads on screen.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STANDALONE = ROOT / "src" / "standalone"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_html_titles_and_rail_say_harkos():
    index = _read("src/standalone/index.html")
    assert "<title>HarkOS · Voice Secretary</title>" in index
    assert '<span class="rail__title">HarkOS</span>' in index
    overlay = _read("src/standalone/overlay.html")
    assert "<title>HarkOS · Broadcast Overlay</title>" in overlay
    assert '<span id="subSpeaker">HarkOS</span>' in overlay


def test_dynamic_document_title_says_harkos():
    main = _read("src/standalone/js/main.js")
    assert "'HarkOS · Tier 4 Approval'" in main
    assert "'HarkOS · Muted'" in main
    assert "'HarkOS · Live'" in main
    assert "'HarkOS · Voice Secretary'" in main
    assert "Could not reach HarkOS server" in main


def test_assistant_speaker_fallback_says_harkos():
    studio = _read("src/standalone/js/views/studio.js")
    assert "|| 'HarkOS'" in studio


def test_no_bare_brand_name_in_shipped_ui_text():
    offenders = []
    for path in STANDALONE.rglob("*"):
        if path.is_dir() or path.suffix not in {".html", ".js"}:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            for m in re.finditer(r"\bHark\b", line):
                # identifiers/attrs are not display text: harkNoticeShown, X-Hark-*, data-i18n keys
                ctx = line[max(0, m.start() - 20):m.end() + 20]
                if re.search(r"(hark|Hark)(Notice|Phase|Symbol|Sample|Task|Settings|Tool|Event|Write|Plain|Promised|Create)", ctx):
                    continue
                if "X-Hark-" in ctx or "harkNotice" in ctx or "harkPhase" in ctx:
                    continue
                offenders.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()[:120]}")
    assert not offenders, offenders[:10]


def test_agent_name_fallback_is_harkos(core):
    assert core.agent_name() == "HarkOS"


def test_persona_styles_say_harkos(core):
    for slug in ("concise", "coach", "briefing"):
        assert "HarkOS" in core.PERSONAS[slug]["style"], slug
        assert not re.search(r"\bHark\b(?!OS)", core.PERSONAS[slug]["style"]), slug


def test_serve_banner_says_harkos():
    serve = _read("hark_serve.py")
    assert "HarkOS standalone listening on" in serve
