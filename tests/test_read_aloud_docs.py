"""A4: read_aloud speaks PDF/DOCX documents by voice.

The extractors already live in hark/tools/files.py (_extract_docx_lines /
_extract_pdf_lines, used by fs_read). read_aloud's loader must route
.docx/.pdf through them instead of rejecting the binary, and the library
listing must offer those files. Missing PDF libraries must fail loudly
with the install hint, never silently.
"""

from __future__ import annotations

import sys
import types
import zipfile
from pathlib import Path
from unittest import mock


def _make_docx(path: Path, paragraphs: list[str]) -> Path:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(
        f'<w:p xmlns:w="{ns}"><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs
    )
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))
    return path


def _settings(core, root: Path):
    return {**core.DEFAULT_SETTINGS, "desktop_tools": True, "project_root": str(root)}


def _reset_reader(tools):
    with tools._READER_LOCK:
        tools._READER_STATE.clear()


def test_read_aloud_reads_real_docx(home, core, monkeypatch):
    """A real .docx in the project root reads aloud, chunked + bookmarked."""
    tools = core._tools()
    root = home.path / "docs"
    root.mkdir(parents=True, exist_ok=True)
    _make_docx(
        root / "รายงานสรุป_2026.docx",
        ["รายงานประจำเดือน", "หัวข้อ: ระบบ hark v3 อ่านออกเสียงได้แล้ว"],
    )
    monkeypatch.setattr(core, "load_settings", lambda: _settings(core, root))
    _reset_reader(tools)

    out = core.run_server_tool("read_aloud", {"source": "รายงานสรุป_2026.docx"})
    assert out["status"] == "reading", out
    assert out["title"] == "รายงานสรุป_2026.docx"
    assert "รายงานประจำเดือน" in out["text"]
    assert "ระบบ hark v3" in out["text"]

    lib = core.run_server_tool("read_aloud", {"action": "list"})
    assert "รายงานสรุป_2026.docx" in lib["files"], lib


class _FakePypdfPage:
    def extract_text(self) -> str:
        return "PDF page one about monthly reports.\nPDF page two continues."


class _FakePypdf:
    def __init__(self, *args, **kwargs):
        self.pages = [_FakePypdfPage()]


def _fake_pypdf_module() -> types.ModuleType:
    mod = types.ModuleType("pypdf")
    mod.PdfReader = _FakePypdf  # type: ignore[attr-defined]
    return mod


def test_read_aloud_reads_pdf_via_pypdf(home, core, monkeypatch):
    """PDF text flows through pypdf when present, with no new dependency."""
    tools = core._tools()
    root = home.path / "docs"
    root.mkdir(parents=True, exist_ok=True)
    (root / "spec.pdf").write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(core, "load_settings", lambda: _settings(core, root))
    _reset_reader(tools)
    monkeypatch.setitem(sys.modules, "pypdf", _fake_pypdf_module())

    out = core.run_server_tool("read_aloud", {"source": "spec.pdf"})
    assert out["status"] == "reading", out
    assert "PDF page one" in out["text"]
    assert "PDF page two" in out["text"]


def test_read_aloud_pdf_without_library_fails_loudly(home, core, monkeypatch):
    """No pypdf/fitz => a clear install hint naming pypdf, never silence."""
    tools = core._tools()
    root = home.path / "docs"
    root.mkdir(parents=True, exist_ok=True)
    (root / "spec.pdf").write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(core, "load_settings", lambda: _settings(core, root))
    _reset_reader(tools)

    with mock.patch.dict("sys.modules", {"pypdf": None, "fitz": None}):
        out = core.run_server_tool("read_aloud", {"source": "spec.pdf"})
    assert "error" in out, out
    assert "pypdf" in out["error"].lower(), out


def test_read_aloud_docx_path_guards_still_hold(home, core, monkeypatch):
    """The existing scope guards still refuse escapes/hidden paths for docx."""
    tools = core._tools()
    root = home.path / "docs"
    root.mkdir(parents=True, exist_ok=True)
    _make_docx(root / "ok.docx", ["inside the project"])
    monkeypatch.setattr(core, "load_settings", lambda: _settings(core, root))
    _reset_reader(tools)

    blocked = core.run_server_tool("read_aloud", {"source": "../secret.docx"})["error"]
    assert "outside the project" in blocked or "Blocked by" in blocked, blocked
    hidden = core.run_server_tool("read_aloud", {"source": ".hidden.docx"})["error"]
    assert "Hidden" in hidden or "Blocked by" in hidden, hidden


def test_read_aloud_bookmark_reload_preserves_6000_char_local_limit(home, core, monkeypatch):
    tools = core._tools()
    root = home.path / "docs"
    root.mkdir(parents=True, exist_ok=True)
    # 12000 chars: 5000 chars/chunk => 3 chunks; 3000 chars/chunk => 4 chunks
    (root / "long.txt").write_text(("alpha beta gamma delta. " * 500), encoding="utf-8")
    monkeypatch.setattr(core, "load_settings", lambda: {**_settings(core, root), "tts_voice": "auto"})
    monkeypatch.setattr(core._tts().SPEAKER, "speak", lambda text, voice="": {"status": "speaking", "engine": "fake"})
    _reset_reader(tools)

    start_out = core.run_server_tool("read_aloud", {"source": "long.txt", "speak": "local", "chars": 5000})
    assert start_out["status"] == "speaking_local", start_out
    expected_total = start_out["total_chunks"]
    assert expected_total <= 3

    _reset_reader(tools)
    resumed_status = core.run_server_tool("read_aloud", {"action": "status", "speak": "local"})
    assert resumed_status["total_chunks"] == expected_total

