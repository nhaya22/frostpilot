"""Decision policies. A policy turns tool results into the next tool calls.

* DeterministicPolicy: hand-written rules for keyless infrastructure testing.
  It is NOT evidence of LLM reasoning and is labelled as such in every trace.
* LLMPolicy (agent/llm_policy.py): the genuine agent.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Generator

from frostpilot.schemas import ToolRequest, ToolResult


@dataclass
class PolicyTurn:
    calls: list[ToolRequest]
    text: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_credits: float | None = None
    latency_ms: float | None = None
    error: str | None = None
    raw_invalid: list[str] = field(default_factory=list)   # malformed calls that could not be parsed


class Policy:
    label = "abstract"
    is_llm = False

    def begin(self, brief: str) -> None: ...

    def next(self, results: list[ToolResult]) -> PolicyTurn:
        raise NotImplementedError

    def nudge(self, message: str) -> None:
        """Feed a runtime notice (e.g. 'you must call a tool') into the next turn."""


def _call(name: str, **args) -> ToolRequest:
    return ToolRequest(call_id=f"det-{uuid.uuid4().hex[:8]}", name=name, arguments=args)


class DeterministicPolicy(Policy):
    label = "deterministic-test-policy (rule-based, NOT an LLM)"

    def __init__(self, max_targets: int = 3):
        self.max_targets = max_targets
        self._gen: Generator[ToolRequest, ToolResult, None] | None = None
        self._pending: ToolResult | None = None

    def begin(self, brief: str) -> None:
        self._gen = self._plan()
        self._first = True

    def next(self, results: list[ToolResult]) -> PolicyTurn:
        try:
            if self._first:
                self._first = False
                req = next(self._gen)
            else:
                req = self._gen.send(results[-1] if results else None)
        except StopIteration:
            return PolicyTurn(calls=[])
        return PolicyTurn(calls=[req], tokens_in=0, tokens_out=0, cost_credits=0.0)

    def _plan(self) -> Generator[ToolRequest, ToolResult, None]:
        r = None
        for _ in range(4):
            r = yield _call("get_weather")
            if r.ok:
                break
        if not r.ok:
            yield _call("finish_mission", outcome="aborted", summary="Weather unavailable after retries; no dispatch without screening data.")
            return
        obs = yield _call("get_observations")
        for rep in (obs.data or {}).get("pending_external_reports", []):
            yield _call("verify_external_report", report_id=rep["report_id"])
        yield _call("find_monitoring_gaps")
        rank = yield _call("rank_segments")
        elig = [c["waypoint_id"] for c in rank.data["top_candidates"] if c["eligible"]][: self.max_targets]
        if not elig:
            yield _call("finish_mission", outcome="no_action_needed",
                        summary="No eligible inspection candidates (low screening risk or adequate monitoring).")
            return
        targets = list(elig)
        route = None
        while targets:
            route = yield _call("plan_route", waypoint_ids=targets, reason="top eligible candidates by priority")
            if route.ok:
                break
            targets = targets[:-1]  # drop lowest-priority target until feasible
        skipped: list[str] = []
        while route is not None and route.ok:
            queue = [t for t in route.data["targets"]]
            replanned = False
            for wp in queue:
                arrival_retries = 0
                while True:
                    d = yield _call("dispatch_rover", waypoint_id=wp, reason="next target on approved route")
                    if not d.ok:
                        break
                    st = yield _call("get_rover_status", wait_seconds=30)
                    while st.ok and st.data["state"] == "moving":
                        st = yield _call("get_rover_status", wait_seconds=30)
                    if not st.ok:
                        return
                    s = st.data["state"]
                    if s == "arrival_failed" and arrival_retries < 1:
                        arrival_retries += 1
                        continue
                    break
                if not d.ok or s in ("arrival_failed",):
                    skipped.append(wp)
                    continue
                if s == "blocked":
                    remaining = [t for t in st.data.get("remaining_targets", []) if t not in skipped]
                    new = None
                    while remaining:
                        new = yield _call("plan_route", waypoint_ids=remaining, reason="replan around obstacle")
                        if new.ok:
                            break
                        skipped.append(remaining.pop(0) if wp == remaining[0] else remaining.pop())
                        new = None
                    route = new
                    replanned = True
                    break
                if s != "arrived":
                    return
                ob = yield _call("read_rover_observation")
                o = ob.data["observation"]
                yield _call("update_segment_state", segment_id=o["segment_id"], observation_id=o["observation_id"])
                if ob.data["hazard_detected"]:
                    pr = "high" if (o.get("friction") or 1) < 0.3 or o["surface_state"] == "ice" else "medium"
                    wo = yield _call("create_work_order", segment_id=o["segment_id"], observation_id=o["observation_id"],
                                     priority=pr, reason=f"Rover observed {o['surface_state']} (friction {o.get('friction')})")
                    if wo.ok:
                        yield _call("verify_work_order", work_order_id=wo.data["work_order_id"])
            if not replanned:
                break
        outcome = "partial" if skipped else "completed"
        yield _call("finish_mission", outcome=outcome,
                    summary=f"Inspection finished; skipped {skipped}" if skipped else "All planned inspections completed.")
