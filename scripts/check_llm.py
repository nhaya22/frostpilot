"""Feasibility experiment 1: does the configured Adaption model make a structured
tool choice from runtime data, accept the tool result, and choose again?

Usage:  python scripts/check_llm.py
Needs:  ADAPTION_API_KEY in .env (never commit it).
Prints: each step, the tool calls the model made, token usage. Exit code 0 on success.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
if not os.getenv("ADAPTION_API_KEY"):
    sys.exit("ADAPTION_API_KEY is not set (copy .env.example to .env and fill it in)")

from adaption import Adaption  # noqa: E402

MODEL = os.getenv("ADAPTION_MODEL", "glm-5.3-flash")
client = Adaption(timeout=45.0, max_retries=1)

TOOLS = [
    {"type": "function", "name": "rank_segments",
     "description": "Return road segments ranked by inspection priority.",
     "parameters": {"type": "object", "properties": {}, "required": []}},
    {"type": "function", "name": "dispatch_rover",
     "description": "Dispatch the simulated rover to one inspection waypoint.",
     "parameters": {"type": "object",
                    "properties": {"waypoint_id": {"type": "string"},
                                   "reason": {"type": "string", "description": "one sentence"}},
                    "required": ["waypoint_id", "reason"]}},
    {"type": "function", "name": "finish_mission",
     "description": "End the mission.",
     "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}},
]

# Two different runtime results: the model must pick the waypoint FROM THE DATA.
RANKINGS = [
    {"candidates": [{"segment_id": "SEG-007", "waypoint_id": "WP-SEG-007", "priority": 0.81, "eligible": True},
                    {"segment_id": "SEG-002", "waypoint_id": "WP-SEG-002", "priority": 0.30, "eligible": False}]},
    {"candidates": [{"segment_id": "SEG-014", "waypoint_id": "WP-SEG-014", "priority": 0.77, "eligible": True},
                    {"segment_id": "SEG-007", "waypoint_id": "WP-SEG-007", "priority": 0.20, "eligible": False}]},
]


def run(ranking: dict) -> list[tuple[str, dict]]:
    history: list = [{"role": "user", "content": "Start the inspection mission. Use tools; dispatch to the single "
                      "highest-priority eligible waypoint, then finish."}]
    calls = []
    for step in range(5):
        t0 = time.perf_counter()
        resp = client.responses.create(model=MODEL, instructions="You are FrostPilot, a road inspection agent. "
                                       "Act only through tools.", input=history, tools=TOOLS)
        dt = time.perf_counter() - t0
        usage = getattr(resp, "usage", None)
        print(f"  step {step}: status={resp.status} {dt:.1f}s usage={usage}")
        fcs = [i for i in resp.output if getattr(i, "type", None) == "function_call"]
        if not fcs:
            print("  model text:", (resp.output_text or "")[:200])
            break
        history += resp.output
        for fc in fcs:
            args = json.loads(fc.arguments or "{}")
            calls.append((fc.name, args))
            print(f"  -> {fc.name}({args})")
            if fc.name == "rank_segments":
                out = ranking
            elif fc.name == "dispatch_rover":
                out = {"ok": True, "state": "moving"}
            else:
                out = {"ok": True}
            history.append({"type": "function_call_output", "call_id": fc.call_id, "output": json.dumps(out)})
        if any(n == "finish_mission" for n, _ in calls):
            break
    return calls


ok = True
for i, rk in enumerate(RANKINGS):
    expected = rk["candidates"][0]["waypoint_id"]
    print(f"run {i + 1}: expect dispatch to {expected}")
    calls = run(rk)
    dispatched = [a.get("waypoint_id") for n, a in calls if n == "dispatch_rover"]
    good = calls and calls[0][0] == "rank_segments" and dispatched == [expected]
    print(f"  RESULT: {'PASS' if good else 'FAIL'} dispatched={dispatched}")
    ok &= bool(good)
sys.exit(0 if ok else 1)
