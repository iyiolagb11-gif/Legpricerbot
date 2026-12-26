"""Day 3 agent demo: a small tool-calling loop with structured output.

Offline on purpose (no API key needed): a task names a tool, the agent
validates the arguments, calls the tool, and returns JSON with the steps
it took. The next step in the plan is swapping the simple router for an
LLM that picks the tool from a plain-English task.

Run:  python agent_demo.py
"""

import ast
import json
import operator
import os

OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def _eval(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
        return OPERATORS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_eval(node.operand)
    raise ValueError("Only numbers and + - * / are allowed")


def calculator(expression: str) -> dict:
    """Safely evaluate a basic arithmetic expression."""
    return {"expression": expression, "result": _eval(ast.parse(expression, mode="eval").body)}


def price_leg(probability: float, odds: float) -> dict:
    """Price one betting leg: edge = probability x odds - 1."""
    if not 0 < probability < 1:
        raise ValueError("probability must be between 0 and 1")
    if odds <= 1:
        raise ValueError("odds must be above 1")
    edge = probability * odds - 1
    return {
        "probability": probability,
        "odds": odds,
        "edge": round(edge, 4),
        "decision": "consider" if edge > 0 else "skip",
        "reason": "Positive edge" if edge > 0 else "No edge at this price",
    }


def read_note(filename: str, max_chars: int = 500) -> dict:
    """Read a .md/.txt note from the current folder only.

    Guardrails: no folders, no parent paths, no other extensions, so the
    agent can never wander into .env or key files.
    """
    if os.path.basename(filename) != filename:
        raise ValueError("Only a plain filename is allowed, no folders")
    if not filename.lower().endswith((".md", ".txt")):
        raise ValueError("Only .md and .txt notes can be read")
    with open(filename, encoding="utf-8") as handle:
        text = handle.read()
    return {
        "filename": filename,
        "lines": text.count("\n") + 1 if text else 0,
        "preview": text[:max_chars],
        "truncated": len(text) > max_chars,
    }


TOOLS = {"calculator": calculator, "price_leg": price_leg, "read_note": read_note}


def run_agent(task: dict) -> dict:
    """Take one structured task, call its tool, return a JSON-ready result."""
    tool_name = task.get("tool")
    if tool_name not in TOOLS:
        return {"ok": False, "error": f"Unknown tool: {tool_name}", "tools": sorted(TOOLS)}
    steps = [f"Selected tool: {tool_name}"]
    try:
        output = TOOLS[tool_name](**task.get("args", {}))
    except (TypeError, ValueError, ZeroDivisionError, SyntaxError, OSError) as exc:
        return {"ok": False, "tool": tool_name, "error": str(exc), "steps": steps}
    steps.append("Tool returned a result")
    return {"ok": True, "tool": tool_name, "output": output, "steps": steps}


if __name__ == "__main__":
    demo_tasks = [
        {"tool": "calculator", "args": {"expression": "(12 + 8) * 3"}},
        {"tool": "price_leg", "args": {"probability": 0.62, "odds": 1.85}},
        {"tool": "price_leg", "args": {"probability": 0.40, "odds": 1.85}},
    ]
    for task in demo_tasks:
        print(json.dumps(run_agent(task), indent=2))
