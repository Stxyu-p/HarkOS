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
    # These tests pin the one-shot script; the persistent worker has its own tests below.
    monkeypatch.setattr(tools, "_uia", lambda: None)
    return calls


def test_click_needs_a_name_or_a_point(tools, sent):
    assert "error" in tools.desktop_click({})
    assert "error" in tools.desktop_click({"name": "   "})
    assert sent == []


def test_click_sends_name_role_and_index(tools, sent):
    tools.desktop_click({"name": "ปิด", "role": "Button", "index": "2"})
    script, payload = sent[-1]
    assert payload == {"name": "ปิด", "role": "Button", "index": 2, "id": ""}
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


class FakeWorker:
    """Stands in for the persistent UIA worker so no PowerShell is spawned."""

    def __init__(self, ok=True, verification=None, elements=None):
        self.ok, self.verification, self.elements = ok, verification, elements or []
        self.calls = []

    def inspect(self, hwnd=None, limit=40):
        self.calls.append(("inspect", hwnd, limit))
        return {"ok": True, "elements": self.elements}

    def invoke(self, hwnd, name, role="", verify=False, element_id=""):
        self.calls.append(("invoke", name, role, verify, element_id))
        return {"ok": self.ok, "name": name, "via": "invoke", "verification": self.verification}


def test_a_named_click_goes_through_the_worker_and_is_verified(tools, sent, monkeypatch):
    worker = FakeWorker(verification={"changed": True, "added": [{"role": "Text", "name": "Saved"}], "removed": []})
    monkeypatch.setattr(tools, "_uia", lambda: worker)

    out = tools.desktop_click({"name": "Save", "role": "Button"})

    assert ("invoke", "Save", "Button", True, "") in worker.calls, "the worker must verify after the click"
    assert out["via"] == "invoke" and out["verification"]["changed"] is True
    assert sent == [], "the one-shot PowerShell path is not used when the worker answers"


def test_an_unchanged_window_after_a_click_says_so(tools, sent, monkeypatch):
    monkeypatch.setattr(tools, "_uia", lambda: FakeWorker(verification={"changed": False, "added": [], "removed": []}))

    out = tools.desktop_click({"name": "Login"})

    assert out["verification"]["changed"] is False
    assert "unchanged" in out["note"], "the model must be told the click may not have landed"


def test_a_failed_worker_click_is_not_replayed_by_a_one_shot_process(tools, sent, monkeypatch):
    monkeypatch.setattr(tools, "_uia", lambda: FakeWorker(ok=False))

    out = tools.desktop_click({"name": "Save"})

    assert out["code"] == "desktop_action_not_confirmed"
    assert out["retry_safe"] is False
    assert sent == [], "an ambiguous click must not be replayed and risk a duplicate side effect"


def test_a_point_or_an_index_never_uses_the_worker(tools, sent, monkeypatch):
    worker = FakeWorker()
    monkeypatch.setattr(tools, "_uia", lambda: worker)

    tools.desktop_click({"x": 10, "y": 20})
    tools.desktop_click({"name": "Row", "index": 3})

    assert worker.calls == [] and len(sent) == 2


def test_the_ui_tree_prefers_the_worker_and_hides_secrets(tools, sent, monkeypatch):
    worker = FakeWorker(elements=[
        {"role": "Button", "name": "Save"},
        {"role": "Edit", "name": "sk-abcdefghijklmnopqrstuvwx"},
        {"role": "Button", "name": "Save"},
    ])
    monkeypatch.setattr(tools, "_uia", lambda: worker)

    out = tools._get_active_ui_tree(20)

    assert out["via"] == "worker" and out["elements"] == [{"role": "Button", "name": "Save"}]
    assert sent == []


def test_the_worker_script_matches_exact_before_loose(tools):
    """'File' must not resolve to 'Profiles': id, exact, prefix, then loose."""
    from hark.tools.desktop import _UIA_WORKER_PS as script
    assert "$exact.Add($e)" in script and "$prefix.Add($e)" in script and "$loose.Add($e)" in script
    assert "$id -and [string]$c.AutomationId -eq $id" in script
    order = script.index("foreach($bucket in @($exact,$prefix,$loose))")
    assert order > script.index("$loose.Add($e)")


def test_the_worker_script_reads_identity_before_invoking(tools):
    from hark.tools.desktop import _UIA_WORKER_PS as script
    assert script.index("$hitName=[string]$hit.Current.Name") < script.index("$hit.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()")


def test_a_hung_worker_is_restarted_instead_of_blocking_forever(tools):
    import threading
    from hark.tools.desktop import _UiaWorker

    class HungProc:
        def __init__(self):
            self.stdin = type("S", (), {"write": lambda *a: None, "flush": lambda *a: None, "close": lambda *a: None})()
            self.stdout = type("S", (), {"readline": lambda *a: threading.Event().wait()})()
            self.killed = False

        def poll(self):
            return None

        def terminate(self):
            self.killed = True

    proc = HungProc()
    worker = _UiaWorker(idle_timeout_s=60, proc_factory=lambda: proc)
    out = worker.request({"op": "inspect"}, timeout_s=0.15)

    assert out["ok"] is False and "did not answer" in out["error"]
    assert worker.is_running is False, "the dead worker must not be reused"


def test_a_click_by_id_alone_is_accepted(tools, sent, monkeypatch):
    worker = FakeWorker(verification={"changed": True, "added": [], "removed": []})
    seen = {}
    worker.invoke = lambda hwnd, name, role="", verify=False, element_id="": (
        seen.update(name=name, role=role, element_id=element_id) or
        {"ok": True, "name": "Save", "via": "invoke", "verification": {"changed": True}}
    )
    monkeypatch.setattr(tools, "_uia", lambda: worker)

    out = tools.desktop_click({"id": "btnSave"})

    assert seen["element_id"] == "btnSave" and out["status"] == "clicked"


def _fake_click_path(core, monkeypatch):
    """Patch the module core actually calls, so no test can touch the real desktop."""
    tools = core._tools()
    calls: list[dict] = []
    monkeypatch.setattr(tools, "_uia", lambda: None)
    monkeypatch.setattr(tools, "_ps_file",
                        lambda script, payload, timeout=15.0:
                        calls.append(payload) or {"status": "clicked", "name": payload.get("name", "")})
    monkeypatch.setattr(core, "load_settings",
                        lambda: {**core.DEFAULT_SETTINGS, "desktop_tools": True})
    return calls


def test_a_destructive_click_parks_at_the_pipeline(core, monkeypatch):
    """act used to propose its own approval; the pipeline owns that gate now."""
    calls = _fake_click_path(core, monkeypatch)

    out = core.run_server_tool("act", {"action": "click", "name": "Delete all"})

    assert out["status"] == "needs_approval" and out["click_only"] is True
    assert calls == [], "nothing may be clicked before the user approves"


def test_an_outbound_click_parks_but_allows_voice(core, monkeypatch):
    _fake_click_path(core, monkeypatch)

    out = core.run_server_tool("act", {"action": "click", "name": "Send"})

    assert out["status"] == "needs_approval" and out["click_only"] is False


def test_a_safe_click_runs_without_asking(core, monkeypatch):
    calls = _fake_click_path(core, monkeypatch)

    core.run_server_tool("act", {"action": "click", "name": "Save"})

    assert calls and calls[-1]["name"] == "Save"



def test_a_worker_timeout_error_is_returned_without_fallback(tools, sent, monkeypatch):
    class UncertainWorker:
        def invoke(self, hwnd, name, role="", verify=False, element_id=""):
            return {"ok": False, "error": "worker did not answer before timeout"}

    monkeypatch.setattr(tools, "_uia", lambda: UncertainWorker())
    out = tools.desktop_click({"name": "Submit"})

    assert out["code"] == "desktop_action_not_confirmed"
    assert "did not answer" in out["error"]
    assert sent == []
