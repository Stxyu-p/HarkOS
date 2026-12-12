"""Comprehensive test suite for hark v3 Tools & Plugins (Phase 1B + 2B)."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import time
from typing import Any
from unittest import mock
import zipfile

import pytest

from hark.core.approvals import ApprovalQueue
from hark.core.events import ProgressBus
from hark.tools.registry import ToolPipeline, ToolRegistry, ToolSpec
from hark.tools.files import (
    write_is_mutating,
    fs_find,
    fs_grep,
    fs_list,
    fs_mkdir,
    fs_move,
    fs_read,
    fs_undo,
    fs_write,
    is_secret_path,
)
from hark.tools.shell import classify_shell, win_run
from hark.tools import desktop
from hark.tools.desktop import MouseGuard, _UiaWorker, parse_hotkey, verify_uia_diff
from hark.tools import vision
from hark.tools.vision import (
    FrameDiffTracker,
    compute_crop_rect,
    compute_dhash,
    encode_rgb_bmp,
    hamming_distance,
    image_changed,
)
from hark.plugins.trinity import (
    MemCoreBridge,
    SkillProofBridge,
    TrimtokBridge,
    expand_phonetic_query,
    trinity_status,
)


# ---------------------------------------------------------------------------
# 1. ToolPipeline & ToolRegistry
# ---------------------------------------------------------------------------

def test_tool_pipeline_middleware_order_and_approval_gates() -> None:
    reg = ToolRegistry()
    bus = ProgressBus()
    queue = ApprovalQueue()
    incidents: list[tuple[str, str]] = []

    reg.register(ToolSpec(
        name="read_doc",
        label="Read document",
        progress_label="Reading document",
        description="Read a doc",
        setting="file_tools",
        mutating=False,
        trimtok_kind="tool",
        verify=lambda args, res, ctx: {"ok": True, "checked": args.get("path")},
        handler=lambda args, ctx: {"text": "x" * 1000, "path": args.get("path")},
    ))
    reg.register(ToolSpec(
        name="edit_doc",
        label="Edit document",
        description="Edit a doc",
        mutating=lambda args, ctx: bool(args.get("destructive")),
        handler=lambda args, ctx: {"status": "edited", "path": args.get("path")},
    ))
    reg.register(ToolSpec(
        name="boom_tool",
        label="Boom",
        description="Always raises",
        mutating=False,
        handler=lambda args, ctx: (_ for _ in ()).throw(RuntimeError("kaboom")),
    ))

    class _FakeTrimtok:
        def compress_output(self, text: str, kind: str = "terminal") -> dict[str, Any]:
            return {"text": text[:20] + "...[folded]", "compressed": True}

    pipe = ToolPipeline(
        reg,
        settings_provider={"file_tools": True},
        approval_queue=queue,
        progress_bus=bus,
        trimtok_bridge=_FakeTrimtok(),
        incident_callback=lambda name, err, args, ctx: incidents.append((name, err)),
    )

    # Enabled check
    disabled = pipe.execute("read_doc", {"path": "notes.md"}, ctx={"settings": {"file_tools": False}})
    assert disabled["code"] == "disabled"

    # Secret guard blocks before handler or approval queue
    secret = pipe.execute("read_doc", {"path": "C:/Users/me/.ssh/id_rsa"})
    assert secret["code"] == "secret_blocked"
    assert any(name == "read_doc" for name, _ in incidents)

    # Free (non-mutating) action runs -> progress start/done -> verify-after-act -> trimtok fold
    ok = pipe.execute("read_doc", {"path": "README.md"})
    assert ok["verification"] == {"ok": True, "checked": "README.md"}
    assert ok["_trimtok_folded"] is True
    assert ok["text"].endswith("[folded]")
    events = bus.poll(0)
    assert any(e["status"] == "working" for e in events)
    assert any(e["status"] == "done" for e in events)

    # Non-mutating edit runs without parking
    free_edit = pipe.execute("edit_doc", {"path": "a.py"})
    assert free_edit["status"] == "edited"

    # Mutating edit parks in ApprovalQueue
    parked = pipe.execute("edit_doc", {"path": "a.py", "destructive": True})
    assert parked["status"] == "needs_approval"
    assert parked["mutating"] is True
    assert parked["approval_id"]

    # Mutating succeeds with explicit approval (voice or UI click)
    ok4 = pipe.execute(
        "edit_doc",
        {"path": "a.py", "destructive": True},
        ctx={"approved": True, "approval_source": "voice"},
    )
    assert ok4["status"] == "edited"

    # Handler exception emits error and calls incident callback
    err_res = pipe.execute("boom_tool", {})
    assert err_res["code"] == "handler_exception"
    assert any(name == "boom_tool" and "kaboom" in msg for name, msg in incidents)


def test_tool_pipeline_trimtok_fail_open() -> None:
    reg = ToolRegistry()
    reg.register(ToolSpec(
        name="noisy", label="Noisy", description="Noisy", mutating=False, trimtok_kind="terminal",
        handler=lambda a, c: {"stdout": "important output"},
    ))

    class _BrokenTrimtok:
        def compress_output(self, text: str, kind: str = "terminal") -> dict[str, Any]:
            raise RuntimeError("trimtok exploded")

    pipe = ToolPipeline(reg, trimtok_bridge=_BrokenTrimtok())
    res = pipe.execute("noisy", {})
    assert res["stdout"] == "important output"
    assert "error" not in res


# ---------------------------------------------------------------------------
# 2. Multi-Root File Toolkit (files.py)
# ---------------------------------------------------------------------------

def _make_docx(path: Path, paragraphs: list[str]) -> None:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))


def test_files_multi_root_discovery_docx_and_secret_blocklist(tmp_path: Path) -> None:
    user_home = tmp_path / "home"
    workspace = user_home / "Workspace"
    project = workspace / "hark"
    docs = user_home / "Documents"
    project.mkdir(parents=True)
    docs.mkdir(parents=True)

    (project / "main.py").write_text("def hello():\n    return 'สวัสดี'\n", encoding="utf-8")
    (project / "src" / "engine").mkdir(parents=True)
    (project / "src" / "engine" / "01_utils.js").write_text("// utils\n", encoding="utf-8")
    (project / ".env").write_text("SECRET_KEY=topsecret\n", encoding="utf-8")
    (project / "keys.json").write_text('{"api_key": "xxx"}', encoding="utf-8")
    ssh_dir = user_home / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "id_rsa").write_text("PRIVATE KEY", encoding="utf-8")

    thai_doc = docs / "รายงานสรุป_2026.docx"
    _make_docx(thai_doc, ["รายงานประจำเดือน", "หัวข้อ: ระบบ hark v3"])
    pdf_file = docs / "spec.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 fake")

    ctx = {"project_root": str(project), "workspace_root": str(workspace), "user_home": str(user_home)}

    # Secret blocklist ALWAYS enforced
    for bad in (".env", ".env.prod", "keys.json", str(ssh_dir / "id_rsa"), "C:/x/Login Data", "C:/x/cert.pem"):
        assert is_secret_path(bad)
    assert "error" in fs_read(".env", ctx=ctx)
    assert "error" in fs_read(str(ssh_dir / "id_rsa"), ctx=ctx)

    # fs_list omits secrets
    listed = fs_list("", depth=2, include_hidden=True, ctx=ctx)
    names = [e["path"] for e in listed["entries"]]
    assert "main.py" in names
    assert ".env" not in names
    assert "keys.json" not in names

    # fs_find supports Thai Unicode filenames across user_home
    found = fs_find("รายงาน", root=str(user_home), ctx=ctx)
    assert found["count"] == 1
    assert found["matches"][0]["name"] == "รายงานสรุป_2026.docx"

    # A multi-word request finds a file whose path carries the words, and the best name ranks first
    (workspace / "lotus-6650-final").mkdir(parents=True, exist_ok=True)
    (workspace / "lotus-6650-final" / "deck.md").write_text("สไลด์\n", encoding="utf-8")
    (workspace / "readme-old.txt").write_text("note\n", encoding="utf-8")
    (project / "README.md").write_text("hello\n", encoding="utf-8")
    token_hit = fs_find("lotus 6650 deck", root=str(workspace), ctx=ctx)
    assert any(m["rel"] == "lotus-6650-final/deck.md" for m in token_hit["matches"]), token_hit
    ranked = fs_find("readme", root=str(workspace), ctx=ctx)
    assert ranked["matches"][0]["name"] == "README.md", ranked["matches"][:3]

    # A grep root that does not exist is an error, not a clean zero-hit answer
    bogus = fs_grep("needle", root=str(tmp_path / "does-not-exist"), ctx=ctx)
    assert "error" in bogus, bogus

    # Nothing by name: offer near misses and say which file mentions it inside
    (project / "notes.txt").write_text("the secret codeword is zebracorn\n", encoding="utf-8")
    miss = fs_find("zebracorn", root=str(project), ctx=ctx)
    assert miss["count"] == 0 and "suggestions" in miss
    assert any(h["rel"] == "notes.txt" for h in miss["content_hits"]), miss

    # fs_read reads absolute path outside project_root (inside user_home) + extracts .docx!
    docx_res = fs_read(str(thai_doc), ctx=ctx)
    assert "รายงานประจำเดือน" in docx_res["text"]
    assert "ระบบ hark v3" in docx_res["text"]

    # A missing relative path must name the resolved absolute target (the
    # caller guessed a cwd-relative path) and offer the near miss that
    # exists, so the model stops re-guessing the same wrong path.
    missing = fs_read("src/engine/01_util.js", ctx=ctx)
    assert "error" in missing
    assert str(project / "src" / "engine" / "01_util.js") in missing["error"], missing
    assert any(s.endswith("01_utils.js") for s in missing.get("suggestions", [])), missing

    # fs_read on .pdf gives clear hint when pypdf/pymupdf unavailable
    with mock.patch.dict("sys.modules", {"pypdf": None, "fitz": None}):
        pdf_res = fs_read(str(pdf_file), ctx=ctx)
        assert "error" in pdf_res and "pypdf" in pdf_res["error"].lower()

    # fs_grep finds Thai text cleanly
    grep_res = fs_grep("สวัสดี", root="", ctx=ctx)
    assert grep_res["count"] == 1
    assert grep_res["hits"][0]["line"] == 2

    # Writes are always mutating under the binary approval gate
    assert write_is_mutating(str(project / "main.py"), ctx) is True
    assert write_is_mutating(str(docs / "note.md"), ctx) is True
    assert write_is_mutating(str(tmp_path / "outside.txt"), ctx) is True


def test_files_write_multi_hunk_toctou_backup_and_undo(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    ctx_base = {"project_root": str(project), "workspace_root": str(project), "user_home": str(tmp_path)}

    # Create new file (unapproved -> preview only)
    preview = fs_write("hello.py", mode="create", new="a = 1\nb = 2\n", ctx=ctx_base)
    assert preview["status"] == "needs_approval"
    assert preview["mutating"] is True
    assert not (project / "hello.py").exists()

    # Create approved
    created = fs_write("hello.py", mode="create", new="a = 1\nb = 2\n", ctx={**ctx_base, "approved": True})
    assert created["status"] == "applied"
    assert (project / "hello.py").read_text(encoding="utf-8") == "a = 1\nb = 2\n"

    # Multi-hunk edit preview + TOCTOU guard
    edit_prev = fs_write(
        "hello.py",
        mode="edit",
        edits=[{"old": "a = 1", "new": "a = 10"}, {"old": "b = 2", "new": "b = 20"}],
        ctx=ctx_base,
    )
    assert edit_prev["status"] == "needs_approval"
    assert "-a = 1" in edit_prev["diff"] and "+b = 20" in edit_prev["diff"]

    # Wrong expected_digest triggers TOCTOU refusal
    stale = fs_write(
        "hello.py",
        mode="edit",
        edits=[{"old": "a = 1", "new": "a = 10"}],
        ctx={**ctx_base, "approved": True, "expected_digest": "deadbeef"},
    )
    assert "TOCTOU" in stale["error"]

    # Matching digest applies and creates .bak-* backup
    applied = fs_write(
        "hello.py",
        mode="edit",
        edits=[{"old": "a = 1", "new": "a = 10"}, {"old": "b = 2", "new": "b = 20"}],
        ctx={**ctx_base, "approved": True, "expected_digest": edit_prev["digest"]},
    )
    assert applied["status"] == "applied"
    assert applied["backup"] and ".bak-" in applied["backup"]
    assert (project / "hello.py").read_text(encoding="utf-8") == "a = 10\nb = 20\n"

    # Undo restores original
    undone = fs_undo("hello.py", ctx=ctx_base)
    assert undone["status"] == "restored"
    assert (project / "hello.py").read_text(encoding="utf-8") == "a = 1\nb = 2\n"


def test_files_mkdir_preview_then_create(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    ctx_base = {"project_root": str(project), "workspace_root": str(project), "user_home": str(tmp_path)}

    preview = fs_mkdir("pkg/sub", ctx=ctx_base)
    assert preview["status"] == "needs_approval"
    assert preview["mutating"] is True
    assert not (project / "pkg" / "sub").exists()

    created = fs_mkdir("pkg/sub", ctx={**ctx_base, "approved": True})
    assert created["status"] == "created"
    assert (project / "pkg" / "sub").is_dir()

    again = fs_mkdir("pkg/sub", ctx={**ctx_base, "approved": True})
    assert again["status"] == "exists"


def test_files_move_preview_then_apply_and_refuse_overwrite(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.txt").write_text("hello\n", encoding="utf-8")
    (project / "b.txt").write_text("old\n", encoding="utf-8")
    ctx_base = {"project_root": str(project), "workspace_root": str(project), "user_home": str(tmp_path)}

    preview = fs_move("a.txt", "c.txt", ctx=ctx_base)
    assert preview["status"] == "needs_approval"
    assert preview["mutating"] is True
    assert (project / "a.txt").exists() and not (project / "c.txt").exists()

    blocked = fs_move("a.txt", "b.txt", ctx={**ctx_base, "approved": True})
    assert "error" in blocked
    assert (project / "a.txt").exists() and (project / "b.txt").read_text(encoding="utf-8") == "old\n"

    moved = fs_move("a.txt", "c.txt", ctx={**ctx_base, "approved": True})
    assert moved["status"] == "moved"
    assert not (project / "a.txt").exists()
    assert (project / "c.txt").read_text(encoding="utf-8") == "hello\n"


# ---------------------------------------------------------------------------
# 3. Native Windows Shell Runner (shell.py)
# ---------------------------------------------------------------------------

def test_shell_classification_binary() -> None:
    # Read-only / safe check commands are free
    assert classify_shell("git status")["mutating"] is False
    assert classify_shell("git diff --stat")["mutating"] is False
    assert classify_shell("git log -n 5")["mutating"] is False
    assert classify_shell("pytest tests/test_v3_tools_body.py -q")["mutating"] is False
    assert classify_shell("python scripts/build.py --check")["mutating"] is False
    assert classify_shell("node --check dashboard/app.js")["mutating"] is False
    assert classify_shell("Get-ChildItem")["mutating"] is False
    assert classify_shell("tasklist")["mutating"] is False
    assert classify_shell("where python")["mutating"] is False

    # Non-read workspace scripts are mutating
    assert classify_shell("python scripts/generate_index.py")["mutating"] is True

    # Destructive/install/system commands are mutating
    for danger in (
        "rm -rf build/",
        "del temp.txt",
        "Remove-Item -Recurse foo",
        "git push origin main",
        "git reset --hard HEAD~1",
        "pip install requests",
        "winget install foo",
        "reg add HKCU\\Software\\Test",
        "git status; Remove-Item important.py",
    ):
        assert classify_shell(danger)["mutating"] is True, f"Expected mutating for: {danger}"


def test_win_run_execution_utf8_and_secret_block(tmp_path: Path) -> None:
    res = win_run("Write-Output 'สวัสดี-hark-utf8'", cwd=str(tmp_path), timeout=15)
    assert res["ok"] is True
    assert "สวัสดี-hark-utf8" in res["stdout"]
    assert res["returncode"] == 0

    failed = win_run("python -c \"import sys; sys.stderr.write('boom-detail'); sys.exit(3)\"",
                     cwd=str(tmp_path), timeout=15)
    assert failed["ok"] is False
    assert failed["returncode"] != 0
    assert "boom-detail" in failed["error"]
    assert "exit code" in failed["error"]

    blocked = win_run("Get-Content .env", cwd=str(tmp_path))
    assert blocked["ok"] is False
    assert blocked["code"] == "secret_blocked"

    # Approval gate enforcement when ctx.enforce_approval_gate=True
    gated = win_run("git push origin main", ctx={"enforce_approval_gate": True})
    assert gated["status"] == "needs_approval"
    assert gated["mutating"] is True


# ---------------------------------------------------------------------------
# 4. Desktop Win32 + MouseGuard + Persistent Auto-Sleeping UIA Worker
# ---------------------------------------------------------------------------

def test_mouse_guard_override_and_resume() -> None:
    pos = [100, 100]
    esc = [False]
    guard = MouseGuard(threshold_px=40, cursor_provider=lambda: (pos[0], pos[1]), escape_provider=lambda: esc[0])

    # Within 40px -> allowed
    pos[0], pos[1] = 120, 110
    assert guard.check() is True
    assert guard.yielded is False

    # Move >40px -> yields immediately
    pos[0], pos[1] = 200, 100
    assert guard.check() is False
    assert guard.yielded is True
    assert "mouse_moved" in guard.reason

    # Resume re-syncs expected cursor
    guard.resume()
    assert guard.yielded is False
    assert guard.check() is True

    # Escape key -> yields immediately
    esc[0] = True
    assert guard.check() is False
    assert guard.reason == "escape_pressed"


def test_desktop_hotkey_clipboard_type_and_uia_worker() -> None:
    assert parse_hotkey("ctrl+l") == [0x11, ord("L")]
    assert parse_hotkey("alt+tab") == [0x12, 0x09]
    assert parse_hotkey("enter") == [0x0D]
    with pytest.raises(ValueError):
        parse_hotkey("ctrl+nonexistentkey")

    # Clipboard-preserving desktop_type (mocked Win32 clipboard + hotkey)
    clip = {"val": "original-clipboard"}
    sent_keys: list[str] = []

    with (
        mock.patch.object(desktop, "_IS_WIN", True),
        mock.patch.object(desktop, "_clipboard_get_text", side_effect=lambda: clip["val"]),
        mock.patch.object(desktop, "_clipboard_set_text", side_effect=lambda t: clip.__setitem__("val", t) or True),
        mock.patch.object(desktop, "desktop_hotkey", side_effect=lambda k: sent_keys.append(k) or {"status": "sent"}),
    ):
        res = desktop.desktop_type("ทดสอบภาษาไทย + English", restore_delay_s=0)
        assert res["status"] == "typed"
        assert res["clipboard_restored"] is True
        assert sent_keys == ["ctrl+v"]
        assert clip["val"] == "original-clipboard"

    # Mocked persistent UIA worker with Verify-After-Act + auto-sleep idle shutdown
    class _FakeProc:
        def __init__(self) -> None:
            self.alive = True
            self.terminated = False
            self._responses = [
                json.dumps({"ok": True, "elements": [{"role": "Button", "name": "Save"}]}),
                json.dumps({"ok": True, "via": "InvokePattern", "hwnd": 42, "name": "Save"}),
                json.dumps({"ok": True, "elements": [{"role": "Button", "name": "Save"}, {"role": "Text", "name": "Saved!"}]}),
            ]
            self.stdin = io.StringIO()
            self.stdout = self

        def poll(self) -> Any:
            return None if self.alive else 0

        def readline(self) -> str:
            return (self._responses.pop(0) + "\n") if self._responses else ""

        def terminate(self) -> None:
            self.alive = False
            self.terminated = True

    fake = _FakeProc()
    worker = _UiaWorker(idle_timeout_s=0.12, proc_factory=lambda: fake)
    assert worker.is_running is False  # lazy spawn!
    res = worker.invoke(42, "Save", verify=True)
    assert res["ok"] is True
    assert res["via"] == "InvokePattern"
    assert res["verification"]["changed"] is True
    assert res["verification"]["added"] == [{"role": "Text", "name": "Saved!"}]

    # Auto-sleeps after idle timeout
    time.sleep(0.25)
    assert fake.terminated is True
    assert worker.is_running is False


def test_verify_uia_diff() -> None:
    diff = verify_uia_diff(
        [{"role": "Button", "name": "Submit"}],
        [{"role": "Button", "name": "Submit"}, {"role": "Text", "name": "Done"}],
    )
    assert diff["changed"] is True
    assert diff["added"] == [{"role": "Text", "name": "Done"}]
    assert diff["removed"] == []


# ---------------------------------------------------------------------------
# 5. Smart Adaptive Vision (vision.py)
# ---------------------------------------------------------------------------

def _solid_or_gradient_bmp(width: int, height: int, pattern: str) -> bytes:
    stride = ((width * 3 + 3) // 4) * 4
    rows = bytearray()
    for y in range(height):
        row = bytearray(stride)
        for x in range(width):
            if pattern == "left_bright":
                v = 240 if x < width // 2 else 15
            elif pattern == "right_bright":
                v = 15 if x < width // 2 else 240
            elif pattern == "stripes":
                v = 230 if (x // 4) % 2 == 0 else 20
            else:
                v = int(255 * x / max(1, width - 1))
            row[x * 3:x * 3 + 3] = bytes((v, v, v))
        rows.extend(row)
    return encode_rgb_bmp(width, height, bytes(rows))


def test_vision_crop_geometry_and_dhash_dedup() -> None:
    screen = (0, 0, 1920, 1080)
    # Desktop mode
    assert compute_crop_rect("desktop", screen_rect=screen) == screen
    # Window mode clamps out-of-bounds edges
    assert compute_crop_rect("window", window_rect=(-50, 100, 900, 1200), screen_rect=screen) == (0, 100, 900, 1080)
    # Cursor mode centers 800x600 and edge-clamps cleanly
    assert compute_crop_rect("cursor", cursor_pos=(960, 540), screen_rect=screen) == (560, 240, 1360, 840)
    assert compute_crop_rect("cursor", cursor_pos=(50, 50), screen_rect=screen) == (0, 0, 800, 600)
    assert compute_crop_rect("cursor", cursor_pos=(1900, 1070), screen_rect=screen) == (1120, 480, 1920, 1080)

    # dHash perceptual diff
    bmp_a = _solid_or_gradient_bmp(64, 48, "left_bright")
    bmp_b = _solid_or_gradient_bmp(64, 48, "right_bright")
    bmp_c = _solid_or_gradient_bmp(64, 48, "stripes")

    assert hamming_distance(compute_dhash(bmp_a), compute_dhash(bmp_a)) == 0
    assert hamming_distance(compute_dhash(bmp_a), compute_dhash(bmp_b)) >= 8
    assert hamming_distance(compute_dhash(bmp_a), compute_dhash(bmp_c)) >= 8

    tracker = FrameDiffTracker()
    assert image_changed(bmp_a, threshold=6, tracker=tracker) is True
    assert image_changed(bmp_a, threshold=6, tracker=tracker) is False  # duplicate skipped!
    assert image_changed(bmp_b, threshold=6, tracker=tracker) is True

    # capture_smart skips duplicate frame via tracker
    t2 = FrameDiffTracker()
    with (
        mock.patch.object(vision, "get_active_window_info", return_value={"hwnd": 1, "title": "Editor", "rect": [0, 0, 800, 600]}),
        mock.patch.object(vision, "capture_rect_jpeg", return_value=(bmp_a, "image/bmp")),
    ):
        first = vision.capture_smart("window", dedup_tracker=t2)
        second = vision.capture_smart("window", dedup_tracker=t2)
        assert first["skipped"] is False and first["mime"] == "image/bmp"
        assert second["skipped"] is True and second["reason"] == "unchanged_frame"


# ---------------------------------------------------------------------------
# 6. Global Agent Trinity Bridge (trinity.py)
# ---------------------------------------------------------------------------

def test_trinity_status_missing_and_present() -> None:
    st_missing = trinity_status(which_fn=lambda _name: None)
    assert st_missing["any_available"] is False
    assert st_missing["memcore"]["available"] is False
    assert st_missing["trimtok"]["enabled"] is False

    st_present = trinity_status(
        enabled={"skill_proof": True, "trimtok": False, "memcore": True},
        which_fn=lambda name: f"C:/bin/{name}.exe",
    )
    assert st_present["any_available"] is True
    assert st_present["skill_proof"]["enabled"] is True
    assert st_present["trimtok"]["available"] is True
    assert st_present["trimtok"]["enabled"] is False


def test_trimtok_fail_open_and_fault_polarity() -> None:
    big_ok = "ok line\n" * 120
    big_with_error = ("info line\n" * 120) + "Traceback (most recent call last):\n  File 'a.py', line 1\nAssertionError: boom\n"

    # Strict fail-open on timeout
    def _timeout_runner(*_a: Any, **_kw: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="trimtok", timeout=0.1)

    t_timeout = TrimtokBridge(binary="trimtok", runner=_timeout_runner)
    res_to = t_timeout.compress_output(big_ok, kind="terminal", guard_ms=100, min_chars=100)
    assert res_to["text"] == big_ok
    assert res_to["compressed"] is False
    assert res_to["fail_open"] is True
    assert res_to["reason"] == "timeout"

    # Fault Polarity Preservation: mock compressor drops error -> bridge restores it!
    def _lossy_runner(*_a: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["trimtok"], 0, stdout="[folded 120 lines]", stderr="")

    t_fault = TrimtokBridge(binary="trimtok", runner=_lossy_runner)
    res_f = t_fault.compress_output(big_with_error, kind="terminal", guard_ms=500, min_chars=100)
    assert "AssertionError: boom" in res_f["text"]
    assert "Traceback (most recent call last):" in res_f["text"]
    assert res_f["fault_preserved"] is True


def test_memcore_dictionary_expansion_and_skill_proof() -> None:
    dictionary = {"ทริมท็อก": "trimtok", "เม็มคอร์": "memcore", "สกิลพรูฟ": "skill-proof"}
    assert "trimtok" in expand_phonetic_query("ตั้งค่า ทริมท็อก ยังไง", dictionary)
    assert "memcore" in expand_phonetic_query("เช็ค เม็มคอร์ หน่อย", dictionary)

    captured_argv: list[list[str]] = []

    def _mock_runner(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        captured_argv.append(list(argv))
        if "search" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout='[{"id":"m1","content":"trimtok guide"}]', stderr="")
        if "remember" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="saved m2", stderr="")
        if "select" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout='{"selected":{"name":"memcore"},"candidates":[]}', stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout='{"tickets":[]}', stderr="")

    mc = MemCoreBridge(binary="memcore", runner=_mock_runner)
    sr = mc.search_with_expansion("หา ทริมท็อก", dictionary=dictionary, project="hark")
    assert sr["ok"] is True
    assert "trimtok" in sr["expanded_query"]
    assert sr["results"][0]["id"] == "m1"

    rem = mc.remember_governed("Always use UTF-8", kind="lesson", project="hark", when_to_use="on Windows")
    assert rem["ok"] is True
    assert "--when-to-use" in captured_argv[-1]

    sp = SkillProofBridge(binary="skill-proof", runner=_mock_runner)
    sel = sp.select_skill("fix memcore query")
    assert sel["ok"] is True
    assert sel["selected"]["name"] == "memcore"
    assert sp.evolve_queue()["ok"] is True
    assert sp.evolve_digest()["ok"] is True


def test_a_project_relative_path_heals_into_the_project_folder(core, tmp_path, monkeypatch):
    """project_root is the workspace, so 'src/x.js' missed one level up and every read failed."""
    import os

    ws = tmp_path / "Workspace"
    (ws / "alpha" / "src").mkdir(parents=True)
    (ws / "beta" / "src").mkdir(parents=True)
    old = ws / "alpha" / "src" / "unit.js"
    new = ws / "beta" / "src" / "unit.js"
    old.write_text("export const alpha = 1\n", encoding="utf-8")
    new.write_text("export const beta = 1\n", encoding="utf-8")
    os.utime(old, (1_000_000, 1_000_000))

    monkeypatch.setattr(core, "load_settings", lambda: {
        **core.DEFAULT_SETTINGS, "project_root": str(ws), "fs_access_mode": "workspace"})
    out = core.run_server_tool("files", {"action": "read", "path": "src/unit.js"}, {})
    assert "error" not in out, out
    assert "beta" in out["text"], "the copy edited last wins"
    assert out["resolved_from"] == "src/unit.js"
    assert out["other_matches"], "the other copy is disclosed, not hidden"


def test_mouse_guard_yield_is_a_window_not_a_latch() -> None:
    """One mouse move used to disable every later coordinate click until the process restarted."""
    now = [100.0]
    pos = [(0, 0)]
    guard = MouseGuard(threshold_px=40, quiet_ms=1000,
                       cursor_provider=lambda: pos[0], escape_provider=lambda: False,
                       clock=lambda: now[0])
    pos[0] = (500, 500)
    assert guard.check() is False and guard.yielded is True
    now[0] += 0.5
    assert guard.check() is False, "still inside the quiet window"
    now[0] += 1.0
    assert guard.check() is True, "the human stopped moving, the guard takes the wheel back"
    assert guard.yielded is False
