"""Live chaos-hardening locks: invalid calls must error before any approval park.

These were found by the 2026-12-12 harkos chaos probe (80 weird inputs through
run_server_tool). Rule: a call that is provably invalid never parks; a valid
mutating call parks only in confirm mode and runs when ctx approval_mode=yolo.
"""

from __future__ import annotations

import pytest

import hark_core


def _run(tool: str, args: dict, ctx: dict | None = None) -> dict:
    return hark_core.run_server_tool(tool, dict(args), dict(ctx or {}))


# --- invalid calls error immediately (never needs_approval) -----------------

INVALID_CASES = [
    ("browser", {"action": "bogus"}),
    ("browser", {"action": "click", "ref": -1}),
    ("browser", {"action": "fill", "ref": 1}),
    ("browser", {"action": "press", "ref": 1, "key": ""}),
    ("browser", {"action": "scroll", "direction": "sideways"}),
    ("browser", {"action": "scroll", "amount": -5}),
    ("browser", {"action": "media_tab", "media_action": "explode"}),
    ("files", {"action": "bogus"}),
    ("files", {"action": "move", "path": "a.txt"}),
    ("files", {"action": "mkdir"}),
    ("files", {"action": "write", "path": "x.txt", "mode": "bogus", "new": "hi"}),
    ("files", {"action": "grep", "pattern": ""}),
    ("shell", {"command": "echo hi", "timeout": -1}),
    ("shell", {"command": "echo hi", "timeout": "soon"}),
    ("act", {"action": "bogus"}),
    ("act", {"action": "click"}),
    ("act", {"action": "hotkey", "keys": ""}),
    ("act", {"action": "type", "text": ""}),
    ("act", {"action": "drag", "x1": 0, "y1": 0, "x2": 0, "y2": 0}),
    ("screen", {"action": "bogus"}),
    ("screen", {"action": "capture", "mode": "orbit"}),
    ("local_mcp", {"action": "bogus"}),
    ("local_mcp", {"action": "call"}),
    ("local_mcp", {"action": "add"}),
    ("dictate", {"action": "bogus"}),
    ("dictate", {"action": "dictionary_add", "spoken": "", "canonical": "x"}),
    ("dictate", {"action": "dictionary_add", "spoken": "x"}),
    ("self_inspect", {"action": "configure"}),
    ("self_inspect", {"action": "configure", "key": "nonexistent_key_xyz", "value": 1}),
    ("self_inspect", {"action": "bogus"}),
    ("remember", {"text": "x", "type": "bogus_type"}),
    ("remember", {"text": "x" * 9000}),
]


@pytest.mark.parametrize("tool,args", INVALID_CASES)
def test_invalid_call_errors_never_parks(tool, args):
    res = _run(tool, args)
    assert res.get("status") != "needs_approval", (tool, args, res)
    assert res.get("error"), (tool, args, res)


# --- valid mutating calls: confirm parks, ctx yolo runs ----------------------

def test_valid_mutating_parks_in_confirm_and_runs_in_yolo_ctx():
    args = {"action": "undo", "path": "nope-chaos.txt"}
    parked = _run("files", args)
    assert parked.get("status") == "needs_approval" or parked.get("mutating") is True

    ran = _run("files", args, {"approval_mode": "yolo"})
    assert ran.get("status") != "needs_approval"
    assert "No backup found" in str(ran.get("error") or ran.get("status") or "")


def test_ctx_approval_mode_overrides_settings_default():
    # settings default is confirm; caller ctx yolo must be honored (no park).
    res = _run("files", {"action": "undo", "path": "nope-chaos.txt"}, {"approval_mode": "yolo"})
    assert res.get("status") != "needs_approval"
    assert res.get("approval_mode") in (None, "yolo")


def test_browser_invalid_ref_errors_instead_of_park():
    for bad in (-1, "false", 1.5):
        res = _run("browser", {"action": "click", "ref": bad})
        assert res.get("error"), (bad, res)
        assert res.get("status") != "needs_approval", (bad, res)
    # ref 0 is the first snapshot index by contract: validator lets it reach
    # the mutating classifier (parks in confirm, never a validation error).
    res0 = _run("browser", {"action": "click", "ref": 0})
    assert res0.get("status") in ("needs_approval", "error")
    assert "ref must" not in str(res0.get("error") or "")


def test_files_create_refuses_to_overwrite_existing_file(tmp_path):
    from hark.tools.files import fs_write

    proj = tmp_path / "proj"
    proj.mkdir()
    target = proj / "a.txt"
    target.write_text("ORIGINAL", encoding="utf-8")
    ctx = {"project_root": str(proj), "workspace_root": str(proj), "user_home": str(tmp_path), "approved": True}
    res = fs_write("a.txt", mode="create", new="REPLACED", ctx=ctx)
    assert res.get("error") and "already exists" in res["error"]
    assert target.read_text(encoding="utf-8") == "ORIGINAL"


def test_files_find_accepts_glob(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "x.py").write_text("a=1", encoding="utf-8")
    res = _run(
        "files",
        {"action": "find", "glob": "*.py", "path": str(proj)},
        {"approval_mode": "yolo"},
    )
    assert not res.get("error"), res
    assert res.get("status") != "needs_approval"


def test_files_grep_invalid_regex_notes_literal_fallback(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("literal [text here\n", encoding="utf-8")
    res = _run(
        "files",
        {"action": "grep", "pattern": "[text", "path": str(proj)},
        {"approval_mode": "yolo"},
    )
    assert not res.get("error"), res
    assert "invalid regex" in str(res.get("note") or "")
    assert res.get("count") == 1  # literal "[text" matched once


def test_files_read_directory_says_so(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    res = _run("files", {"action": "read", "path": str(proj)}, {"approval_mode": "yolo", "project_root": str(proj)})
    assert res.get("error") and "directory" in res["error"]
    assert "not found" not in res["error"]
