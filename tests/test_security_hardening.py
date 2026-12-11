"""Regression tests for security hardening in PR 1."""

from __future__ import annotations

import pytest

from hark.core.policy import classify_shell_command
from hark.tools.files import fs_grep, fs_list
from hark_tools import _local_mcp_mutating


@pytest.mark.parametrize("command", [
    "echo safe & whoami",
    "echo safe\nrm -rf ./data",
    "echo $(whoami)",
    "powershell -Command Get-ChildItem",
    "python -c \"import os; print(os.getcwd())\"",
])
def test_shell_classifier_fails_closed_on_unparsed_execution_syntax(command):
    result = classify_shell_command(command)
    assert result["mutating"] is True


def test_shell_classifier_keeps_simple_read_commands_automatic():
    result = classify_shell_command("git status")
    assert result["mutating"] is False


@pytest.mark.parametrize("action", ["call", "add", "remove", "unknown"])
def test_local_mcp_non_list_actions_are_mutating(action):
    assert _local_mcp_mutating({"action": action}, {}) is True


def test_local_mcp_listing_is_read_only():
    assert _local_mcp_mutating({"action": "list"}, {}) is False


def test_file_scans_do_not_follow_symlink_directories_or_files(tmp_path):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("outside-scope-secret", encoding="utf-8")
    (root / "inside.txt").write_text("inside-workspace", encoding="utf-8")

    try:
        (root / "linked-dir").symlink_to(outside, target_is_directory=True)
        (root / "linked-file.txt").symlink_to(outside / "secret.txt")
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are not available on this platform")

    ctx = {"project_root": str(root), "workspace_root": str(root), "fs_access_mode": "project"}
    listing = fs_list("", ctx=ctx)
    assert all("linked-dir" not in item["path"] for item in listing["entries"])
    assert all("linked-file.txt" not in item["path"] for item in listing["entries"])

    grep = fs_grep("outside-scope-secret", root="", ctx=ctx)
    assert grep["count"] == 0


@pytest.mark.parametrize("command", [
    "printenv",
    "env",
    "set",
    "gci env:",
    "Get-ChildItem env:",
    "echo $env:GEMINI_API_KEY",
])
def test_shell_classifier_flags_env_secret_probes_tier4(command):
    result = classify_shell_command(command)
    assert result["mutating"] is True


def test_shell_classifier_allows_powershell_set_cmdlets():
    result = classify_shell_command("Set-Location src")
    assert result["mutating"] is False


def test_legacy_edit_line_and_undo_edit_are_mutating(tmp_path, monkeypatch):
    import hark_core
    import hark_tools

    hark_tools.register_core_tools(hark_core)
    assert hark_tools.REGISTRY.get("edit_line").mutating is True
    assert hark_tools.REGISTRY.get("undo_edit").mutating is True

    monkeypatch.setattr(
        hark_core,
        "load_settings",
        lambda: {**hark_core.DEFAULT_SETTINGS, "project_root": str(tmp_path), "file_tools": True, "file_edits": True},
    )
    hark_core.APPROVAL_QUEUE.clear()
    res = hark_core.run_server_tool("undo_edit", {"path": "a.py"}, context={})
    assert res["status"] == "needs_approval"
    assert res["mutating"] is True

