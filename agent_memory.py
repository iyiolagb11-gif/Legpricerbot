"""Simple file-based memory for the agent demo (Agentic AI plan, Day 5).

Stores short notes in a local JSON file so the agent can remember facts
between runs: remember(key, value), recall(key), list_keys(), forget(key).
Refuses to store anything that looks like a secret (keys, tokens, passwords).
No API key needed.
"""
import json
import os
import re

DEFAULT_PATH = "agent_memory.json"
SECRET_PATTERN = re.compile(r"(api[_-]?key|token|password|secret|private[_-]?key)", re.I)


class AgentMemory:
    def __init__(self, path=DEFAULT_PATH):
        self.path = path
        self._data = self._load()

    def _load(self):
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    def _save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, sort_keys=True)

    def remember(self, key, value):
        key = str(key).strip()
        if not key:
            return {"ok": False, "reason": "empty key"}
        if SECRET_PATTERN.search(key) or SECRET_PATTERN.search(str(value)):
            return {"ok": False, "reason": "refused: looks like a secret, use environment variables"}
        self._data[key] = value
        self._save()
        return {"ok": True, "key": key}

    def recall(self, key, default=None):
        return self._data.get(str(key).strip(), default)

    def list_keys(self):
        return sorted(self._data.keys())

    def forget(self, key):
        key = str(key).strip()
        if key in self._data:
            del self._data[key]
            self._save()
            return {"ok": True, "forgot": key}
        return {"ok": False, "reason": "key not found"}


if __name__ == "__main__":
    mem = AgentMemory()
    print(mem.remember("favourite_market", "Over 1.5 total goals"))
    print("recall:", mem.recall("favourite_market"))
    print("keys:", mem.list_keys())
