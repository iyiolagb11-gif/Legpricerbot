"""Tests for agent_memory.py. Run: python test_agent_memory.py"""
import os
import tempfile

from agent_memory import AgentMemory


def run_tests():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "mem.json")
        mem = AgentMemory(path)

        assert mem.remember("name", "GB")["ok"] is True
        assert mem.recall("name") == "GB"
        assert mem.recall("missing") is None
        assert mem.list_keys() == ["name"]

        # Persists across instances (survives a restart).
        mem2 = AgentMemory(path)
        assert mem2.recall("name") == "GB"

        # Secrets are refused, never stored.
        assert mem.remember("api_key", "abc123")["ok"] is False
        assert mem.remember("note", "my password is hunter2")["ok"] is False
        assert "api_key" not in mem.list_keys()

        assert mem.forget("name")["ok"] is True
        assert mem.recall("name") is None
        assert mem.forget("name")["ok"] is False

    print("All 9 tests passed")


if __name__ == "__main__":
    run_tests()
