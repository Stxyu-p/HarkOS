"""path_args: which arguments get path-checked. Pure parsing, so it runs on every platform.

The bug this pins: a global value-flag table let `cat -n /etc/shadow` and `ls -d /root/.ssh` skip the
secret-path check, because the flag was believed to eat the argument after it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def shell():
    path = Path(__file__).resolve().parent.parent / "hark_shell.py"
    spec = importlib.util.spec_from_file_location("hark_shell_paths", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_flag_never_hides_the_path_after_it(shell):
    assert shell.path_args("cat", ["-n", "/etc/shadow"]) == ["/etc/shadow"]
    assert shell.path_args("cat", ["-A", "/root/.ssh/id_rsa"]) == ["/root/.ssh/id_rsa"]
    assert shell.path_args("ls", ["-d", "/root/.ssh"]) == ["/root/.ssh"]
    assert shell.path_args("ls", ["-la", "/etc/passwd"]) == ["/etc/passwd"]


def test_grep_still_checks_the_file_after_its_pattern(shell):
    assert shell.path_args("grep", ["pattern", "/etc/shadow"]) == ["/etc/shadow"]
    assert shell.path_args("grep", ["-n", "pattern", "/etc/shadow"]) == ["/etc/shadow"]
    assert shell.path_args("grep", ["-i", "pattern", "a.txt", "b.txt"]) == ["a.txt", "b.txt"]


def test_a_value_flag_of_that_program_still_hides_its_value(shell):
    assert shell.path_args("head", ["-n", "5", "/etc/shadow"]) == ["/etc/shadow"]
    assert shell.path_args("tail", ["-n", "20", "/var/log/syslog"]) == ["/var/log/syslog"]
    assert shell.path_args("grep", ["-A", "3", "pattern", "a.txt"]) == ["a.txt"]


def test_find_checks_its_folder_not_its_option_values(shell):
    assert shell.path_args("find", ["src", "-maxdepth", "2", "-name", "*.py"]) == ["src"]


def test_a_flag_with_an_equals_value_is_checked_unless_it_is_a_value_flag(shell):
    assert shell.path_args("cat", ["--unknown=/etc/shadow"]) == ["/etc/shadow"]
    assert shell.path_args("head", ["-n", "5", "a.txt"]) == ["a.txt"]


def test_no_program_can_hide_a_path_with_a_flag_it_does_not_own(shell):
    for prog, args in (("wc", ["-l", "/etc/shadow"]), ("file", ["-b", "/root/.ssh/id_rsa"]),
                       ("stat", ["-c", "%s", "/etc/shadow"])):
        assert "/etc/shadow" in shell.path_args(prog, args) or "/root/.ssh/id_rsa" in shell.path_args(prog, args)


def test_a_workspace_under_a_dot_folder_can_read_its_own_files(shell, tmp_path):
    root = tmp_path / ".local" / "work"
    (root / "src").mkdir(parents=True)
    target = root / "src" / "a.py"
    target.write_text("print('hi')\n", encoding="utf-8")
    assert shell.path_refusal(str(target), root) is None


def test_a_dot_folder_inside_the_workspace_is_still_refused(shell, tmp_path):
    root = tmp_path / "work"
    (root / ".ssh").mkdir(parents=True)
    target = root / ".ssh" / "id_rsa"
    target.write_text("x\n", encoding="utf-8")
    assert shell.path_refusal(str(target), root) is not None
