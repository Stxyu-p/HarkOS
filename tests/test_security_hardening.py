"""Regression tests for security hardening in PR 1."""

from __future__ import annotations

import pytest

from hark.core.policy import AutonomyTier, classify_shell_command
from hark.tools.files import fs_grep, fs_list
from hark_tools import _local_mcp_tier


@pytest.mark.parametrize("command", [
    "echo safe & whoami",
    "echo safe\nrm -rf ./data",
    "echo $(whoami)",
    "powershell -Command Get-ChildItem",
    "python -c \"import os; print(os.getcwd())\"",
])
def test_shell_classifier_fails_closed_on_unparsed_execution_syntax(command):
    result = classify_shell_command(command)
    assert result["tier"] == AutonomyTier.TIER_4_CLICK_ONLY
    assert result["click_only"] is True


def test_shell_classifier_keeps_simple_read_commands_automatic():
    result = classify_shell_command("git status")
    assert result["tier"] == AutonomyTier.TIER_0_AUTO_READ
    assert result["click_only"] is False


@pytest.mark.parametrize("action", ["call", "add", "remove", "unknown"])
def test_local_mcp_non_list_actions_require_click_only(action):
    assert _local_mcp_tier({"action": action}, {}) == 4


def test_local_mcp_listing_is_read_only():
    assert _local_mcp_tier({"action": "list"}, {}) == 0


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
