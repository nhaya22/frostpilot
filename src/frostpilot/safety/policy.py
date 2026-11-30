"""Safety gateway: the ONLY path from an agent decision to a tool.

Order of checks for every request (all in code, independent of the LLM):
  1. kill switch / cancellation
  2. mission budgets (tool calls, wall time)
  3. tool allowlist
  4. argument schema (pydantic, extra fields forbidden)
  5. state-transition table
  6. per-tool retry limit
  7. tool-specific preconditions inside the handler (PolicyDenied)
Every request, result and denial is written to the audit trail; denials are
also stored in the policy_violations table.
"""
from __future__ import annotations

import json
import time

from pydantic import ValidationError

from frostpilot.schemas import MissionState, ToolError, ToolRequest, ToolResult
from frostpilot.tools.context import MissionContext, PolicyDenied, ToolFailure
from frostpilot.tools.registry import TOOLS

S = MissionState
_WORK = {S.COLLECTING, S.VALIDATING, S.ASSESSING, S.PLANNING, S.EXECUTING, S.OBSERVING, S.REPLANNING,
         S.UPDATING, S.VERIFYING}

# Allowed state transitions caused by tool calls. Terminal/degraded transitions are made by the runner only.
TRANSITIONS: dict[MissionState, set[MissionState]] = {
    S.IDLE: {S.COLLECTING, S.VALIDATING},
    S.COLLECTING: {S.COLLECTING, S.VALIDATING, S.ASSESSING, S.COMPLETED},
    S.VALIDATING: {S.VALIDATING, S.COLLECTING, S.ASSESSING, S.COMPLETED},
    S.ASSESSING: {S.ASSESSING, S.VALIDATING, S.COLLECTING, S.PLANNING, S.COMPLETED},
    S.PLANNING: {S.PLANNING, S.ASSESSING, S.EXECUTING, S.COMPLETED},
    S.EXECUTING: {S.EXECUTING, S.OBSERVING, S.REPLANNING, S.COMPLETED},
    S.OBSERVING: {S.OBSERVING, S.UPDATING, S.EXECUTING, S.REPLANNING, S.COMPLETED},
    S.REPLANNING: {S.REPLANNING, S.ASSESSING, S.EXECUTING, S.COMPLETED},
    S.UPDATING: {S.UPDATING, S.VERIFYING, S.EXECUTING, S.REPLANNING, S.ASSESSING, S.COMPLETED},
    S.VERIFYING: {S.VERIFYING, S.UPDATING, S.EXECUTING, S.REPLANNING, S.ASSESSING, S.COMPLETED},
    S.DEGRADED: {S.COMPLETED},
}
MAX_CONSECUTIVE_TOOL_FAILURES = 3   # same tool + same arguments
MAX_TOTAL_TOOL_FAILURES = 8         # same tool, any arguments, per mission


def _summ(d: dict | None, limit: int = 3000) -> str:   # audit copy for humans; the model gets full results separately
    s = json.dumps(d, default=str) if d is not None else ""
    return s if len(s) <= limit else s[:limit] + "…"


class SafetyGateway:
    def __init__(self, ctx: MissionContext):
        self.ctx = ctx

    def _target_state(self, name: str) -> MissionState:
        st = TOOLS[name].state
        if name == "plan_route" and (self.ctx.route is not None or self.ctx.blocked_edges):
            return S.REPLANNING
        if name == "get_rover_status" and self.ctx.state in (S.OBSERVING, S.UPDATING, S.VERIFYING):
            return self.ctx.state  # status checks do not move the mission backwards
        return st

    def _deny(self, req: ToolRequest, code: str, msg: str, t0: float, *, violation: bool = True, retry: int = 0) -> ToolResult:
        ctx = self.ctx
        if violation:
            ctx.db.log_violation(ctx.mission_id, req.name, req.arguments, code, msg)
        ctx.audit.log("policy_denial", state=ctx.state.value, tool=req.name, arguments=req.arguments,
                      error=f"{code}: {msg}", retry=retry, duration_ms=(time.perf_counter() - t0) * 1000)
        res = ToolResult(call_id=req.call_id, name=req.name, ok=False, denied=True,
                         error=ToolError(code=code, message=msg), duration_ms=(time.perf_counter() - t0) * 1000)
        ctx.db.log_tool_call(ctx.mission_id, req.call_id, req.name, req.arguments, False, True, f"{code}: {msg}", None,
                             res.duration_ms)
        return res

    def execute(self, req: ToolRequest) -> ToolResult:
        ctx = self.ctx
        t0 = time.perf_counter()
        ctx.tool_calls += 1
        if ctx.killswitch.is_tripped():
            return self._deny(req, "cancelled", "emergency stop is active; no tool calls are permitted", t0)
        if ctx.finished:
            return self._deny(req, "mission_finished", "mission already finished", t0)
        if ctx.tool_calls > ctx.cfg.max_tool_calls:
            return self._deny(req, "budget_exhausted", f"tool-call budget {ctx.cfg.max_tool_calls} exhausted", t0)
        elapsed = (time.monotonic() - ctx.started_monotonic)
        if elapsed > ctx.cfg.max_mission_seconds:
            return self._deny(req, "time_exhausted", f"mission time budget {ctx.cfg.max_mission_seconds}s exhausted", t0)
        spec = TOOLS.get(req.name)
        if spec is None:
            return self._deny(req, "not_in_allowlist", f"tool '{req.name}' does not exist or is not permitted", t0)
        try:
            args = spec.args.model_validate(req.arguments)
        except ValidationError as e:
            errs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5])
            return self._deny(req, "invalid_arguments", errs, t0, violation=False)
        target = self._target_state(req.name)
        if target not in TRANSITIONS.get(ctx.state, set()):
            return self._deny(req, "state_transition",
                              f"'{req.name}' ({target.value}) is not allowed from state {ctx.state.value}", t0)
        fkey = f"{req.name}:{json.dumps(args.model_dump(exclude={'reason'}), sort_keys=True, default=str)}"
        fails = ctx.consecutive_failures.get(fkey, 0)
        total_fails = ctx.consecutive_failures.get(f"{req.name}:*", 0)
        if fails >= MAX_CONSECUTIVE_TOOL_FAILURES or total_fails >= MAX_TOTAL_TOOL_FAILURES:
            return self._deny(req, "retry_limit", f"'{req.name}' with these arguments failed {fails} times "
                              f"({total_fails} failures in total); change the request", t0, retry=fails)

        ctx.audit.log("tool_call", state=ctx.state.value, tool=req.name, arguments=args.model_dump(),
                      explanation=getattr(args, "reason", None), retry=fails)
        try:
            data = spec.handler(ctx, args)
        except PolicyDenied as e:
            return self._deny(req, e.rule, e.detail, t0, retry=fails)
        except ToolFailure as e:
            ctx.consecutive_failures[fkey] = fails + 1
            ctx.consecutive_failures[f"{req.name}:*"] = total_fails + 1
            dur = (time.perf_counter() - t0) * 1000
            ctx.audit.log("tool_result", state=ctx.state.value, tool=req.name, error=f"{e.code}: {e.message}",
                          retry=fails + 1, duration_ms=dur)
            ctx.db.log_tool_call(ctx.mission_id, req.call_id, req.name, args.model_dump(), False, False,
                                 f"{e.code}: {e.message}", None, dur)
            return ToolResult(call_id=req.call_id, name=req.name, ok=False,
                              error=ToolError(code=e.code, message=e.message + (" (retryable)" if e.retryable else "")),
                              duration_ms=dur)
        except Exception as e:  # handler bug or simulator error: fail closed, never crash the mission
            ctx.consecutive_failures[fkey] = fails + 1
            ctx.consecutive_failures[f"{req.name}:*"] = total_fails + 1
            dur = (time.perf_counter() - t0) * 1000
            ctx.audit.log("error", state=ctx.state.value, tool=req.name, error=f"internal_error: {type(e).__name__}: {e}",
                          duration_ms=dur)
            ctx.db.log_tool_call(ctx.mission_id, req.call_id, req.name, args.model_dump(), False, False,
                                 f"internal_error: {e}", None, dur)
            return ToolResult(call_id=req.call_id, name=req.name, ok=False,
                              error=ToolError(code="internal_error", message=f"{type(e).__name__}: {e}"), duration_ms=dur)

        ctx.consecutive_failures[fkey] = 0
        if target != ctx.state:
            ctx.db.set_mission_state(ctx.mission_id, ctx.state, target, f"tool {req.name}")
            ctx.audit.log("state_change", state=target.value, tool=req.name,
                          result_summary=f"{ctx.state.value} -> {target.value}")
            ctx.state = target
        dur = (time.perf_counter() - t0) * 1000
        summary = _summ(data)
        ctx.audit.log("tool_result", state=ctx.state.value, tool=req.name, result_summary=summary, duration_ms=dur,
                      provenance=_provenance(req.name, ctx))
        ctx.db.log_tool_call(ctx.mission_id, req.call_id, req.name, args.model_dump(), True, False, None, summary, dur)
        return ToolResult(call_id=req.call_id, name=req.name, ok=True, data=data, duration_ms=dur)


def _provenance(name: str, ctx: MissionContext) -> str | None:
    if name == "get_weather" and ctx.weather is not None:
        return ctx.weather.source
    if name in ("get_observations",):
        return "synthetic RWIS (scenario)"
    if name == "read_rover_observation":
        return f"simulated rover ({ctx.sim.name} simulator)"
    if name == "verify_external_report":
        return "untrusted external text, deterministic extraction"
    return None
