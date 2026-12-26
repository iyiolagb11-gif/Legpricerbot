"""Tests for agent_demo. Run: python -m pytest test_agent_demo.py -q
(No pytest? python test_agent_demo.py also works.)"""

import os
import tempfile

from agent_demo import run_agent


def test_calculator():
    result = run_agent({"tool": "calculator", "args": {"expression": "(12 + 8) * 3"}})
    assert result["ok"] and result["output"]["result"] == 60


def test_positive_edge_is_considered():
    result = run_agent({"tool": "price_leg", "args": {"probability": 0.62, "odds": 1.85}})
    assert result["output"]["decision"] == "consider"
    assert result["output"]["edge"] == 0.147


def test_negative_edge_is_skipped():
    result = run_agent({"tool": "price_leg", "args": {"probability": 0.40, "odds": 1.85}})
    assert result["output"]["decision"] == "skip"


def test_unknown_tool_is_rejected():
    result = run_agent({"tool": "send_money", "args": {}})
    assert not result["ok"]


def test_read_note_reads_a_local_note():
    with tempfile.TemporaryDirectory() as folder:
        with open(os.path.join(folder, "note.md"), "w", encoding="utf-8") as handle:
            handle.write("hello agent\nsecond line")
        previous = os.getcwd()
        os.chdir(folder)
        try:
            result = run_agent({"tool": "read_note", "args": {"filename": "note.md"}})
        finally:
            os.chdir(previous)
    assert result["ok"] and result["output"]["lines"] == 2
    assert "hello agent" in result["output"]["preview"]


def test_read_note_refuses_secrets_and_folders():
    for filename in (".env", "../secret.txt", "keys/api.txt"):
        result = run_agent({"tool": "read_note", "args": {"filename": filename}})
        assert not result["ok"], filename


if __name__ == "__main__":
    test_calculator()
    test_positive_edge_is_considered()
    test_negative_edge_is_skipped()
    test_unknown_tool_is_rejected()
    test_read_note_reads_a_local_note()
    test_read_note_refuses_secrets_and_folders()
    print("All 6 tests passed")
