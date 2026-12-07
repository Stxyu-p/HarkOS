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
