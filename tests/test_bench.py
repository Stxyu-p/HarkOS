import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
from routing import load_cases, score  # noqa: E402


def test_score_computes_accuracy_by_category():
    rows = [
        {"category": "memory", "expected_tool": "recall_memory", "actual_tool": "recall_memory", "args_ok": True},
        {"category": "memory", "expected_tool": "recall_memory", "actual_tool": "ask_hermes", "args_ok": False},
        {"category": "job", "expected_tool": "ask_hermes", "actual_tool": "ask_hermes", "args_ok": True},
    ]
    r = score(rows)
    assert r["accuracy"] == pytest.approx(2 / 3)
    assert r["by_category"]["memory"] == pytest.approx(0.5)
    assert r["confusion"][("recall_memory", "ask_hermes")] == 1


def test_every_case_has_a_category_and_an_expectation():
    cases = load_cases(Path(__file__).resolve().parent.parent / "bench" / "cases.json")
    assert len(cases) == 30
    assert {c["category"] for c in cases} == {"fact", "job", "monitor", "memory", "steer", "stop"}
    assert all(c["expected_tool"] for c in cases)
