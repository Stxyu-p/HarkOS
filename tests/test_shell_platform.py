"""The one behaviour every host must agree on: an unsupported host refuses, it never half-runs.

test_shell.py is skipped where the sandbox cannot work; this file is not, so the refusal itself
stays pinned on every platform.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def shell():
    spec = importlib.util.spec_from_file_location("hark_shell_platform", ROOT / "hark_shell.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_plain_command_is_refused_off_posix_and_allowed_on_it(shell, tmp_path):
    argv, why = shell.check_command("ls", tmp_path, tmp_path)
    if os.name == "posix":
        assert argv == ["ls"] and why == ""
    else:
        assert argv is None and "POSIX" in why


def test_execute_refuses_rather_than_spawning_nothing(shell, tmp_path):
    out = shell.execute(["ls"], tmp_path)
    if os.name == "posix":
        assert "output" in out or "error" in out
    else:
        assert out.get("refused") is True and "POSIX" in str(out.get("reason", ""))
