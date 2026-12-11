"""Wave 1 Task 2 tests: 18-tool catalog consolidation, self_inspect, fuzzy workspace heal, MCP schema-on-error."""

import json
from pathlib import Path
import hark_core
from hark.tools.self_inspect import (
    resolve_fuzzy_workspace_path,
    run_self_inspect,
    self_inspect_mutating,
)


def test_live_catalog_consolidated_to_18_tools_and_35pct_smaller():
    settings = {**hark_core.load_settings(), "browser_tools": True, "screen_look": True}
    cat = hark_core.tool_catalog(settings)
    names = [t["declaration"]["name"] for t in cat]
    assert len(names) == 20, f"Expected 20 tools (18 Wave 1 + forge + dictate A3), got {len(names)}: {names}"
    for hidden in (
        "read_file", "grep_project", "edit_line", "undo_edit",
        "desktop_open", "media_control", "desktop_context", "system_check", "evolve",
    ):
        assert hidden not in names
    assert "self_inspect" in names and "browser" in names and "forge" in names and "dictate" in names
    total_chars = sum(len(json.dumps(t["declaration"], ensure_ascii=False)) for t in cat)
    assert total_chars <= 9000, f"Schema chars {total_chars} exceeded Wave 2 9,000-char cap"
    assert total_chars <= int(15974 * 0.65), f"Schema chars {total_chars} exceeded 65% cap ({int(15974 * 0.65)})"


def test_self_inspect_configure_mutating_and_secret_rejection():
    assert self_inspect_mutating({"action": "status"}, {}) is False
    assert self_inspect_mutating({"action": "configure", "key": "turn_detection", "value": "snappy"}, {}) is True
    assert self_inspect_mutating({"action": "configure", "key": "project_root", "value": "C:\\Work"}, {}) is True
    assert self_inspect_mutating({"action": "configure", "key": "voice_approval", "value": True}, {}) is True
    assert self_inspect_mutating({"action": "configure", "key": "browser_tools", "value": True}, {}) is True
    # Review Focus #1: secret keys & fs_access_mode escalation unconditionally rejected
    for bad_key in ("api_key", "brain_api_key", "fs_access_mode"):
        res = run_self_inspect({"action": "configure", "key": bad_key, "value": "x"})
        assert "error" in res


def test_fuzzy_workspace_path_heals_phonetic_and_typos(tmp_path: Path):
    (tmp_path / "memcore").mkdir()
    (tmp_path / "hark").mkdir()
    matched, suggestions = resolve_fuzzy_workspace_path(
        "memcall", tmp_path, dictionary={"phonetic_map": {"เมมคอร์": "memcore"}}
    )
    assert matched == tmp_path / "memcore"
    matched2, _ = resolve_fuzzy_workspace_path(
        "เมมคอร์", tmp_path, dictionary={"phonetic_map": {"เมมคอร์": "memcore"}}
    )
    assert matched2 == tmp_path / "memcore"
    no_match, suggs = resolve_fuzzy_workspace_path("zzz_unknown", tmp_path)
    assert no_match is None and isinstance(suggs, list)


def test_mcp_call_attaches_expected_schema_on_validation_error(monkeypatch):
    import hark_mcp
    schema = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
    monkeypatch.setattr(hark_mcp, "load_mcp_servers", lambda _h=None: {"github": {"command": "echo", "args": []}})

    def fake_rpc(_cfg, method, _params=None, **_kw):
        if method == "tools/list":
            return {"tools": [{"name": "search_repositories", "description": "Search", "inputSchema": schema}]}
        return {"isError": True, "content": [{"type": "text", "text": "Invalid input: query required"}]}

    monkeypatch.setattr(hark_mcp, "_rpc_exchange", fake_rpc)
    hark_mcp._SCHEMA_CACHE.clear()
    res = hark_mcp.call_server_tool("github", "search_repositories", {"q": "hark"})
    assert res["status"] == "error"
    assert res["expected_schema"] == schema


def test_step2_tool_schemas_and_screen_windows_alias():
    import hark_tools

    settings = {**hark_core.load_settings(), "browser_tools": True, "screen_look": True, "desktop_tools": True}
    decls = {t["declaration"]["name"]: t["declaration"] for t in hark_core.tool_catalog(settings)}
    edits_items = decls["files"]["parameters"]["properties"]["edits"]["items"]
    assert edits_items["type"] == "OBJECT"
    assert {"old", "new", "replace_all"} <= set(edits_items["properties"])
    assert {"media_action", "steps"} <= set(decls["act"]["parameters"]["properties"])
    assert "amount" in decls["browser"]["parameters"]["properties"]

    focus_err = hark_tools.v3_act({"action": "focus"})
    assert "list_windows" in focus_err["error"]
    win_alias = hark_tools.v3_screen({"action": "windows"})
    assert win_alias["status"] == "ok" and "windows" in win_alias

