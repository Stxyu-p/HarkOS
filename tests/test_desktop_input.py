"""desktop_click / desktop_scroll: the guard rails, the payload, and the two bugs found live.

No window is touched here; the PowerShell bridge is captured instead. The script text is
asserted because both real bugs were ordering bugs inside it.
"""

from __future__ import annotations

import os

import pytest


@pytest.fixture()
def tools(core, monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    import hark_tools

    hark_tools.bind_core(core)
    return hark_tools


@pytest.fixture()
def sent(monkeypatch, tools):
    calls: list[tuple[str, dict]] = []

    def fake_ps_file(script_body, payload, timeout=15.0):
        calls.append((script_body, payload))
        return {"status": "clicked", "name": payload.get("name", ""), "via": "invoke"}

    monkeypatch.setattr(tools, "_ps_file", fake_ps_file)
    return calls


def test_click_needs_a_name_or_a_point(tools, sent):
    assert "error" in tools.desktop_click({})
    assert "error" in tools.desktop_click({"name": "   "})
    assert sent == []


def test_click_sends_name_role_and_index(tools, sent):
    tools.desktop_click({"name": "ปิด", "role": "Button", "index": "2"})
    script, payload = sent[-1]
    assert payload == {"name": "ปิด", "role": "Button", "index": 2}
    assert script is tools._CLICK_PS


def test_click_accepts_a_point(tools, sent):
    tools.desktop_click({"x": 400, "y": 300})
    _, payload = sent[-1]
    assert (payload["x"], payload["y"]) == (400, 300)
    assert payload["name"] == ""


def test_click_index_falls_back_to_zero(tools, sent):
    tools.desktop_click({"name": "ok", "index": "not-a-number"})
    assert sent[-1][1]["index"] == 0


def test_click_prefers_exact_label_over_substring(tools):
    """'File' must not resolve to 'Profiles': exact, then prefix, then loose."""
    script = tools._CLICK_PS
    assert "$exact.Add" in script and "$prefix.Add" in script and "$loose.Add" in script
    order = [script.index("foreach ($bucket in @($exact, $prefix, $loose))")]
    assert order, "the buckets must be consumed in exact/prefix/loose order"


def test_click_reads_identity_before_invoking(tools):
    """Invoke() destroys the element, so reading Name afterwards yields ''."""
    script = tools._CLICK_PS
    assert script.index("$hitName = [string]$cur.Name") < script.index("$pat.Invoke()")
    assert "name = $hitName" in script
    assert "name = [string]$cur.Name" not in script


def test_scroll_rejects_unknown_direction(tools, sent):
    for bad in ["diagonal", "sideways", "up-left"]:
        assert "error" in tools.desktop_scroll({"direction": bad})
    assert sent == []


def test_scroll_defaults_to_down_when_unspecified(tools, sent):
    for empty in [{}, {"direction": ""}, {"direction": None}]:
        tools.desktop_scroll(empty)
        assert sent[-1][1]["direction"] == "down"


def test_scroll_sends_direction_amount_and_optional_point(tools, sent):
    tools.desktop_scroll({"direction": "UP", "amount": "5"})
    script, payload = sent[-1]
    assert payload == {"direction": "up", "amount": 5}
    assert script is tools._SCROLL_PS

    tools.desktop_scroll({"direction": "down", "amount": "x", "x": 10, "y": 20})
    payload = sent[-1][1]
    assert payload["amount"] == 3 and (payload["x"], payload["y"]) == (10, 20)


def test_powershell_bridge_forces_utf8_stdout(tmp_path, tools, monkeypatch):
    """PS 5.1 writes CP874 by default, which mangles Thai labels into replacement chars."""
    captured: dict[str, str] = {}

    class FakeProc:
        stdout = '{"status": "ok"}'
        stderr = ""

    def fake_run(cmd, **kwargs):
        captured["script"] = open(cmd[cmd.index("-File") + 1], encoding="utf-8-sig").read()
        return FakeProc()

    monkeypatch.setattr(tools.subprocess, "run", fake_run)
    tools._ps_file("param([string]$ArgFile)\n'marker'\n", {"limit": 5})
    assert "param([string]$ArgFile)" in captured["script"]
    assert "[Console]::OutputEncoding" in captured["script"]
    # param() must stay the first statement, or PowerShell refuses the script
    assert captured["script"].lstrip().startswith("param")
