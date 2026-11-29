"""Mission runner: bounded agent loop around a policy and the safety gateway."""
from __future__ import annotations

import concurrent.futures as cf
import time
import uuid
from dataclasses import dataclass

from frostpilot.agent.policies import Policy, PolicyTurn
from frostpilot.config import Settings
from frostpilot.geo.network import RoadNetwork
from frostpilot.safety.audit import Auditor
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.safety.policy import SafetyGateway
from frostpilot.schemas import Mission, MissionState, RoverState, ToolRequest, utcnow
from frostpilot.sim.base import SimulatorAdapter
from frostpilot.sim.scenario import PublicScenario
from frostpilot.storage.db import Database
from frostpilot.tools.context import MissionContext
from frostpilot.tools.registry import TOOLS, FinishArgs, finish_mission

S = MissionState


class MissionRejected(Exception):
    pass


@dataclass
class MissionResult:
    mission_id: str
    run_id: str
    state: str
    outcome: str
    summary: str
    trace_path: str
    tool_calls: int
    llm_calls: int
    cost_credits: float
    duration_s: float


def build_brief(ctx: MissionContext, trigger: str) -> str:
    st = ctx.sim.get_status()
    return (f"Monitoring run triggered by: {trigger}. Time (UTC): {utcnow().isoformat(timespec='seconds')}.\n"
            f"Road network: {len(ctx.net.segments)} segments ({'synthetic' if ctx.net.is_synthetic else 'real'} data). "
            f"Rover 'rover-1' ({ctx.sim.name} simulator) is {st.state.value} at depot {ctx.net.depot_node}.\n"
            f"Weather source: {ctx.weather_source}. Mission limits: at most {ctx.cfg.max_targets} inspection targets, "
            f"route <= {ctx.cfg.max_route_distance_m:.0f} m, <= {ctx.cfg.max_tool_calls} tool calls.\n"
            "Decide whether inspection is needed, carry it out, and finish the mission.")


class MissionRunner:
    def __init__(self, *, cfg: Settings, db: Database, net: RoadNetwork, sim: SimulatorAdapter, pub: PublicScenario,
                 policy: Policy, killswitch: KillSwitch, scenario_name: str, trigger: str = "manual",
                 trigger_key: str | None = None, weather_source: str | None = None, listeners=None):
        self.cfg, self.db, self.net, self.sim, self.pub = cfg, db, net, sim, pub
        self.policy, self.ks = policy, killswitch
        self.trigger = trigger
        self.trigger_key = trigger_key or f"{trigger}:{uuid.uuid4().hex[:8]}"
        self.run_id = f"run-{utcnow().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:4]}"
        self.mission_id = f"M-{uuid.uuid4().hex[:8]}"
        self.scenario_name = scenario_name
        self.weather_source = weather_source or cfg.weather_source
        self.audit = Auditor(db, cfg.trace_dir, self.run_id, self.mission_id)
        for fn in listeners or []:
            self.audit.listeners.append(fn)
        self.ctx: MissionContext | None = None
        self.llm_calls = 0
        self.cost = 0.0
        self.current_decision = ""
        self.done = False
        self._pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm")

    # -------------------------------------------------------------- helpers
    def _policy_next(self, results) -> PolicyTurn | None:
        """Run policy.next in a worker so an emergency stop interrupts a pending LLM request."""
        fut = self._pool.submit(self.policy.next, results)
        while True:
            try:
                return fut.result(timeout=0.1)
            except cf.TimeoutError:
                if self.ks.is_tripped():
                    fut.cancel()
                    return None

    def _finalize(self, state: MissionState, outcome: str, summary: str) -> None:
        ctx = self.ctx
        if ctx.state != state:
            self.db.set_mission_state(self.mission_id, ctx.state, state, outcome)
            ctx.state = state
        self._save_snapshot()
        self.db.finish_mission(self.mission_id, state, outcome, summary)
        self.audit.log("mission_end", state=state.value, result_summary=outcome, explanation=summary,
                       cancelled=state == S.CANCELLED)

    def _save_snapshot(self) -> None:
        """Record what the operator needs to review this mission later (history / replay / reports).

        Read-only with respect to the mission: it never changes a decision, and a failure here is logged, not raised.
        """
        ctx = self.ctx
        try:
            st = self.sim.get_status()
            extra = getattr(self.sim, "turnarounds", None)
            self.db.save_snapshot(self.mission_id, {
                "scenario": self.scenario_name, "policy": self.policy.label, "is_llm": self.policy.is_llm,
                "trigger": self.trigger, "weather_source": self.weather_source,
                "weather": ctx.weather.model_dump(mode="json") if ctx.weather else None,
                "candidates": [c.model_dump() for c in ctx.candidates],
                "route": None if not ctx.route else {"targets": ctx.route.targets,
                                                     "distance_m": ctx.route.total_distance_m,
                                                     "path": self.net.path_latlng(ctx.route.node_path, extra)},
                "rover_path": self.net.path_latlng(st.path_taken, extra),
                "distance_travelled_m": round(st.distance_travelled_m, 1),
                "blocked_edges": sorted(ctx.blocked_edges), "inspected": sorted(ctx.inspected),
                "reports": list(ctx.reports.values()),
                "llm_calls": self.llm_calls, "cost_credits": round(self.cost, 6), "tool_calls": ctx.tool_calls,
            })
        except Exception as e:   # pragma: no cover - defensive
            self.audit.log("decision", state=ctx.state.value, explanation=f"mission snapshot not saved: {e!r}")

    def _safe_terminate(self, reason: str) -> None:
        """Bounded, deterministic wind-down: let movement settle, then return to depot without the policy."""
        ctx = self.ctx
        self.audit.log("decision", state=S.DEGRADED.value, explanation=f"safe termination: {reason}")
        self.db.set_mission_state(self.mission_id, ctx.state, S.DEGRADED, reason)
        ctx.state = S.DEGRADED
        end = time.monotonic() + 30
        while self.sim.get_status().state == RoverState.moving and time.monotonic() < end and not self.ks.is_tripped():
            self.sim.wait(0.2)
        if self.sim.get_status().state == RoverState.moving:
            self.ks.trip(f"safe termination could not settle rover: {reason}", source="runner")
            return
        if not ctx.finished and not self.ks.is_tripped():
            res = finish_mission(ctx, FinishArgs(outcome="aborted", summary=f"Safe termination: {reason}"))
            self.audit.log("tool_result", state=ctx.state.value, tool="finish_mission(runner)", result_summary=str(res))

    # -------------------------------------------------------------- main loop
    def run(self) -> MissionResult:
        t_start = time.monotonic()
        if self.ks.is_tripped():
            raise MissionRejected("emergency stop is active; human reset required")
        mission = Mission(mission_id=self.mission_id, run_id=self.run_id, trigger=self.trigger,
                          mode=self.policy.label, scenario=self.scenario_name)
        import sqlite3
        try:
            self.db.create_mission(mission, self.trigger_key)
        except sqlite3.IntegrityError as e:
            raise MissionRejected(f"duplicate trigger or another mission is active ({e})")
        self.db.seed_segments(self.net.segments.values())
        ctx = self.ctx = MissionContext(cfg=self.cfg, net=self.net, db=self.db, sim=self.sim, pub=self.pub,
                                        audit=self.audit, killswitch=self.ks, mission_id=self.mission_id,
                                        started_at=utcnow(), weather_source=self.weather_source,
                                        started_monotonic=t_start)
        self.ks.attach(sim=self.sim, auditor=self.audit)
        gateway = SafetyGateway(ctx)
        self.audit.log("mission_start", state=S.IDLE.value,
                       explanation=f"trigger={self.trigger} policy={self.policy.label} scenario={self.scenario_name} "
                                   f"simulator={self.sim.name} weather={self.weather_source}",
                       provenance="all road-surface data in this run are SIMULATED")
        llm_calls, cost, invalid_streak, llm_errors = 0, 0.0, 0, 0
        results = []
        try:
            self.policy.begin(build_brief(ctx, self.trigger))
            while True:
                if self.ks.is_tripped():
                    self._finalize(S.CANCELLED, "cancelled", "emergency stop")
                    break
                if time.monotonic() - t_start > self.cfg.max_mission_seconds:
                    self._safe_terminate("mission time budget exhausted")
                    self._finalize(S.FAILED, "time_budget_exhausted", "safe termination")
                    break
                if self.policy.is_llm and (llm_calls >= self.cfg.max_llm_calls or cost >= self.cfg.max_cost_credits):
                    self._safe_terminate("LLM call/cost budget exhausted")
                    self._finalize(S.FAILED, "llm_budget_exhausted", "safe termination")
                    break
                turn = self._policy_next(results)
                if turn is None:
                    self._finalize(S.CANCELLED, "cancelled", "emergency stop during model request")
                    break
                if self.policy.is_llm:
                    llm_calls += 1
                    cost += turn.cost_credits or 0.0
                    self.llm_calls, self.cost = llm_calls, cost
                    self.audit.log("llm_call", state=ctx.state.value, tokens_in=turn.tokens_in,
                                   tokens_out=turn.tokens_out, cost_credits=turn.cost_credits,
                                   duration_ms=turn.latency_ms, error=turn.error,
                                   result_summary=f"{len(turn.calls)} tool call(s): {[c.name for c in turn.calls]}",
                                   explanation=(turn.text or None) and turn.text[:300])
                if turn.error:
                    llm_errors += 1
                    if llm_errors > 2:
                        self._safe_terminate(f"model unavailable: {turn.error}")
                        self._finalize(S.FAILED, "llm_unavailable", turn.error)
                        break
                    time.sleep(min(2 ** llm_errors, 5))
                    results = []
                    continue
                llm_errors = 0
                if not turn.calls:
                    invalid_streak += 1
                    self.audit.log("error", state=ctx.state.value,
                                   error="policy returned no valid tool call" + (f"; malformed: {turn.raw_invalid}" if turn.raw_invalid else ""))
                    if invalid_streak >= self.cfg.max_consecutive_invalid or not self.policy.is_llm:
                        self._safe_terminate("policy stopped producing valid tool calls")
                        self._finalize(S.FAILED, "invalid_policy_output", "safe termination")
                        break
                    self.policy.nudge("You must act through exactly the provided tools. If the mission is done, call finish_mission.")
                    results = []
                    continue
                results = []
                if turn.calls:
                    c0 = turn.calls[0]
                    self.current_decision = f"{c0.name}: {c0.arguments.get('reason') or ''}".strip(': ')
                for call in turn.calls:
                    res = gateway.execute(call)
                    results.append(res)
                    if ctx.finished or self.ks.is_tripped():
                        break
                all_bad = all(r.denied and r.error and r.error.code in ("invalid_arguments", "not_in_allowlist",
                                                                         "state_transition") for r in results)
                invalid_streak = invalid_streak + 1 if all_bad else 0
                if ctx.finished:
                    st = S.COMPLETED if ctx.finish_outcome != "aborted" else S.FAILED
                    self._finalize(st, ctx.finish_outcome, ctx.finish_summary or "")
                    break
                if invalid_streak >= self.cfg.max_consecutive_invalid:
                    self._safe_terminate(f"{invalid_streak} consecutive invalid/denied turns")
                    self._finalize(S.FAILED, "repeated_invalid_actions", "safe termination")
                    break
                if any(r.error and r.error.code in ("budget_exhausted", "time_exhausted") for r in results):
                    self._safe_terminate("mission budget exhausted")
                    self._finalize(S.FAILED, "budget_exhausted", "safe termination")
                    break
        except Exception as e:
            self.audit.log("error", state=ctx.state.value, error=f"runner crash: {type(e).__name__}: {e}")
            try:
                self.sim.stop()
            finally:
                self._finalize(S.FAILED, "runner_error", f"{type(e).__name__}: {e}")
        finally:
            self.done = True
            self.ks.detach()
            self._pool.shutdown(wait=False, cancel_futures=True)
        m = self.db.get_mission(self.mission_id)
        return MissionResult(mission_id=self.mission_id, run_id=self.run_id, state=m["state"], outcome=m["outcome"] or "",
                             summary=m["summary"] or "", trace_path=str(self.audit.trace_path),
                             tool_calls=ctx.tool_calls, llm_calls=llm_calls, cost_credits=round(cost, 6),
                             duration_s=round(time.monotonic() - t_start, 2))
