"""Wave 1 Task 5 tests: real multi-step function-calling in BrainClient._chat_gemini() and MissionRunner."""

from pathlib import Path
from hark.llm.brain import BrainClient, BrainConfig
from hark.agent.runner import MissionRunner


def test_brain_gemini_parses_function_calls_and_handles_malformed():
    seen_payloads = []

    def fake_post(url, headers, payload, timeout):
        seen_payloads.append(payload)
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"functionCall": {"name": "files", "args": {"action": "read", "path": "README.md"}}}
                        ]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 20, "totalTokenCount": 70},
        }

    client = BrainClient(BrainConfig(mode="gemini", api_key="AIzaFakeKey1234567890"), requester=fake_post)
    res = client.chat(
        [{"role": "user", "content": "read README"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "files",
                    "description": "Read",
                    "parameters": {"type": "object", "properties": {"action": {"type": "string"}}},
                },
            }
        ],
    )
    assert len(res["tool_calls"]) == 1
    assert res["tool_calls"][0]["name"] == "files"
    assert res["tool_calls"][0]["arguments"] == {"action": "read", "path": "README.md"}
    assert "tools" in seen_payloads[0]

    # Review Focus #4: malformed / empty candidates never crash
    bad_client = BrainClient(
        BrainConfig(mode="gemini", api_key="AIzaFakeKey1234567890"),
        requester=lambda *a: {"candidates": []},
    )
    bad_res = bad_client.chat([{"role": "user", "content": "hi"}], tools=[])
    assert bad_res["tool_calls"] == [] and bad_res["text"] == ""


def test_mission_runner_passes_tools_and_completes_multistep(tmp_path: Path):
    seen_tools = []
    turn = {"n": 0}

    class StubBrain:
        def chat(self, messages, *, tools=None, system="", max_tokens=1024):
            seen_tools.append(tools)
            turn["n"] += 1
            if turn["n"] == 1:
                return {"text": "", "tool_calls": [{"id": "c1", "name": "files", "arguments": {"action": "list"}}]}
            return {"text": "Found 2 files.", "tool_calls": []}

    runner = MissionRunner(restore_on_init=False, journal_path=tmp_path / "m.db", snapshot_root=tmp_path / "snaps")
    mid = runner.start_mission(
        "list files",
        brain=StubBrain(),
        tools=[{"type": "function", "function": {"name": "files", "description": "Files", "parameters": {"type": "object"}}}],
        tool_executor=lambda name, args, approved=False: {"ok": True, "files": ["a.py", "b.py"]},
    )
    rec = runner.wait(mid, timeout=5.0)
    assert rec.state.value == "done"
    assert seen_tools[0] and seen_tools[0][0]["function"]["name"] == "files"


def test_brain_gemini_preserves_properties_uses_header_rotates_pool_and_coalesces_tool_turns():
    from hark.llm.brain import BrainError
    from hark.llm.pool import KeyPool

    seen = []

    def fake_post(url, headers, payload, timeout):
        seen.append({"url": url, "headers": headers, "payload": payload})
        if len(seen) == 1:
            raise BrainError("rate limited", status=429, provider="gemini")
        return {
            "candidates": [{"content": {"parts": [{"text": "done"}]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
        }

    pool = KeyPool(keys_loader=lambda: ["AIzaFirstKey000000000001", "AIzaSecondKey00000000002"])
    client = BrainClient(BrainConfig(mode="gemini", model="gemini-3.8-flash"), pool=pool, requester=fake_post)
    res = client.chat(
        [
            {"role": "user", "content": "check two files"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "name": "files", "arguments": {"action": "read", "path": "a.py"}},
                    {"id": "c2", "name": "files", "arguments": {"action": "read", "path": "b.py"}},
                ],
            },
            {"role": "tool", "name": "files", "content": '{"ok": true, "file": "a.py"}'},
            {"role": "tool", "name": "files", "content": '{"ok": true, "file": "b.py"}'},
        ],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "files",
                    "description": "Files",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": ["read", "list"]},
                            "path": {"type": "string"},
                        },
                        "required": ["action"],
                    },
                },
            }
        ],
    )
    assert res["text"] == "done"
    assert len(seen) == 2
    # API key goes in x-goog-api-key header, NEVER in URL query string
    assert "?key=" not in seen[0]["url"] and "AIza" not in seen[0]["url"]
    assert seen[0]["headers"].get("x-goog-api-key") == "AIzaFirstKey000000000001"
    assert seen[1]["headers"].get("x-goog-api-key") == "AIzaSecondKey00000000002"
    # Tool parameter properties preserved with uppercase Gemini types
    props = seen[0]["payload"]["tools"][0]["functionDeclarations"][0]["parameters"]["properties"]
    assert props["action"]["type"] == "STRING"
    assert props["action"]["enum"] == ["read", "list"]
    assert props["path"]["type"] == "STRING"
    # Consecutive role="tool" messages coalesced into a single role="user" turn with 2 functionResponse parts
    tool_turn = seen[0]["payload"]["contents"][-1]
    assert tool_turn["role"] == "user"
    assert len(tool_turn["parts"]) == 2
    assert all("functionResponse" in p for p in tool_turn["parts"])


def test_mission_runner_attaches_scope_key_and_json_tool_outputs(tmp_path: Path):
    import json

    seen_messages = []
    proposed = []
    turn = {"n": 0}

    class StubQueue:
        def propose(self, action, summary, detail="", tier=2, payload=None, **_kw):
            proposed.append(payload)
            return type("Item", (), {"id": "ap1", "tier": tier, "click_only": False, "status": "approved", "decision_source": "ui_click"})()

        def get(self, aid):
            return type("Item", (), {"id": aid, "status": "approved", "decision_source": "ui_click"})()

    class StubBrain:
        def chat(self, messages, *, tools=None, system="", max_tokens=1024):
            seen_messages.append(list(messages))
            turn["n"] += 1
            if turn["n"] == 1:
                return {"text": "", "tool_calls": [{"id": "c1", "name": "files", "arguments": {"action": "write", "path": "hark/a.py"}}]}
            return {"text": "written", "tool_calls": []}

    def exec_tool(name, args, approved=False):
        if not approved:
            return {"needs_approval": True, "tier": 2, "summary": "Write hark/a.py"}
        return {"ok": True, "written": True}

    runner = MissionRunner(restore_on_init=False, journal_path=tmp_path / "m.db", snapshot_root=tmp_path / "snaps")
    mid = runner.start_mission(
        "write file",
        brain=StubBrain(),
        approval_queue=StubQueue(),
        tool_executor=exec_tool,
    )
    rec = runner.wait(mid, timeout=5.0)
    assert rec.state.value == "done"
    assert proposed and proposed[0].get("scope_key") == "files:write:hark"
    tool_msgs = [m for m in seen_messages[-1] if m.get("role") == "tool"]
    assert tool_msgs and json.loads(tool_msgs[0]["content"]) == {"ok": True, "written": True}
