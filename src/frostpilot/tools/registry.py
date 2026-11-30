"""Agent tools: typed argument models, handlers and the state each tool belongs to.

Handlers do the real work against the geo engine, simulator and database. They
raise PolicyDenied for rule violations and ToolFailure for operational failures;
the SafetyGateway (safety/policy.py) is the only caller.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from frostpilot.geo.routing import network_distances, plan_route as geo_plan_route, shortest_path
from frostpilot.geo.scoring import rank_candidates, segment_uncertainty, validate_observations, weather_risk
from frostpilot.safety.net import DestinationNotAllowed, safe_get_json
from frostpilot.safety.untrusted import extract_report
from frostpilot.schemas import (MissionState, Observation, Quality, RoverState, SourceType, SurfaceState,
                                WeatherSnapshot, WorkOrder, utcnow)
from frostpilot.tools.context import MissionContext, PolicyDenied, ToolFailure

S = MissionState


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(Args):
    pass


class VerifyReportArgs(Args):
    report_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,40}$")


class PlanRouteArgs(Args):
    waypoint_ids: list[str] = Field(min_length=1, max_length=5, description="Inspection waypoint ids, e.g. WP-SEG-007")
    reason: str = Field(max_length=300, description="One sentence: why these targets")


class DispatchArgs(Args):
    waypoint_id: str = Field(pattern=r"^WP-[A-Za-z0-9_\-]{1,40}$")
    reason: str = Field(max_length=300)


class RoverStatusArgs(Args):
    wait_seconds: float = Field(default=20, ge=0, le=30, description="Block up to this long for the rover to settle")


class UpdateSegmentArgs(Args):
    segment_id: str
    observation_id: str


class CreateWorkOrderArgs(Args):
    segment_id: str
    observation_id: str
    priority: Literal["low", "medium", "high"]
    reason: str = Field(min_length=5, max_length=400)


class VerifyWorkOrderArgs(Args):
    work_order_id: str


class FinishArgs(Args):
    outcome: Literal["completed", "no_action_needed", "partial", "aborted"]
    summary: str = Field(min_length=5, max_length=1500)


# ====================================================================== handlers
def _now() -> datetime:
    return utcnow()


def _candidate_brief(c) -> dict:
    return {"segment_id": c.segment_id, "waypoint_id": c.waypoint_id, "name": c.name, "priority": c.priority,
            "R_risk": c.risk, "U_uncertainty": c.uncertainty, "I_importance": c.importance, "D_proximity": c.proximity,
            "network_distance_m": c.network_distance_m, "eligible": c.eligible, "reasons": c.reasons[:4]}


def _extra(ctx: MissionContext) -> dict:
    """Closure-turnaround edges reported by the simulator (reverse of the edge the rover arrived on)."""
    return dict(getattr(ctx.sim, "turnarounds", {}) or {})


def get_weather(ctx: MissionContext, a: NoArgs) -> dict:
    ctx.weather_attempts += 1
    if ctx.weather_source == "live":
        try:
            d = safe_get_json("https://api.open-meteo.com/v1/forecast", {
                "latitude": ctx.cfg.weather_lat, "longitude": ctx.cfg.weather_lon,
                "current": "temperature_2m,precipitation,snowfall,weather_code,wind_speed_10m",
                "hourly": "temperature_2m,snowfall", "forecast_hours": 6, "timezone": "UTC"}, timeout_s=8.0)
        except DestinationNotAllowed as e:
            raise PolicyDenied("network_allowlist", str(e))
        except httpx.TimeoutException:
            raise ToolFailure("timeout", "Open-Meteo did not respond within 8 s", retryable=True)
        except (httpx.HTTPError, ValueError) as e:
            raise ToolFailure("unavailable", f"Open-Meteo error: {type(e).__name__}", retryable=True)
        cur = d["current"]
        vt = datetime.fromisoformat(cur["time"]).replace(tzinfo=timezone.utc)
        w = WeatherSnapshot(source="Open-Meteo forecast API (real)", is_synthetic=False, fetched_at=_now(), valid_time=vt,
                            air_temp_c=cur["temperature_2m"], precipitation_mm=cur["precipitation"],
                            snowfall_cm=cur["snowfall"], weather_code=cur.get("weather_code"),
                            wind_speed_kmh=cur.get("wind_speed_10m"),
                            forecast_min_temp_c=min(d["hourly"]["temperature_2m"]),
                            forecast_snowfall_cm=sum(d["hourly"]["snowfall"]))
    else:
        if ctx.weather_attempts <= ctx.pub.weather_failures:
            time.sleep(0.2)
            raise ToolFailure("timeout", f"weather service timed out (attempt {ctx.weather_attempts})", retryable=True)
        w = ctx.pub.weather
    ctx.weather = w
    r, reasons = weather_risk(w)
    return {"weather": w.model_dump(mode="json"), "screening_risk_base": round(r, 3), "risk_reasons": reasons,
            "note": "Screening risk is a reason to inspect, not a confirmed hazard."}


def get_road_state(ctx: MissionContext, a: NoArgs) -> dict:
    st = ctx.sim.get_status()
    states = ctx.db.all_segment_states()
    counts: dict[str, int] = {}
    for s in states:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    return {"network_source": ctx.net.source, "network_is_synthetic": ctx.net.is_synthetic,
            "segments": len(ctx.net.segments), "depot": ctx.net.depot_node,
            "rover": {"state": st.state.value, "node": st.node_id}, "persistent_status_counts": counts,
            "limits": {"max_targets": ctx.cfg.max_targets, "max_route_distance_m": ctx.cfg.max_route_distance_m}}


def _obs_from_row(r: dict) -> Observation:
    return Observation(observation_id=r["observation_id"], segment_id=r["segment_id"], lon=r["lon"], lat=r["lat"],
                       observed_at=datetime.fromisoformat(r["observed_at"]), source_type=SourceType(r["source_type"]),
                       source_id=r["source_id"], surface_state=SurfaceState(r["surface_state"]),
                       surface_temp_c=r["surface_temp_c"], friction=r["friction"], quality=Quality(r["quality"]),
                       quality_flags=json.loads(r["quality_flags"] or "[]"), is_synthetic=bool(r["is_synthetic"]),
                       provenance=r["provenance"] or "", mission_id=r["mission_id"])


def get_observations(ctx: MissionContext, a: NoArgs) -> dict:
    now = _now()
    validated = validate_observations(ctx.pub.station_observations, ctx.net, now, ctx.cfg)
    for o in validated:
        ctx.db.insert_observation(o)
    # keep previously accepted external-report and rover observations
    keep = [o for o in ctx.observations if o.source_type != SourceType.rwis_synthetic]
    # rover readings from EARLIER missions that are still fresh: what the fleet already verified tonight counts as
    # knowledge, so the next mission moves on to the next most important unknown roads instead of repeating them
    have = {o.observation_id for o in keep}
    since = (now - timedelta(hours=ctx.cfg.stale_after_h)).isoformat()
    earlier = [_obs_from_row(r) for r in ctx.db.recent_rover_observations(since)
               if r["observation_id"] not in have and r["mission_id"] != ctx.mission_id]
    ctx.observations = validated + keep + earlier
    ctx.observations_loaded = True
    by_q: dict[str, int] = {}
    for o in validated:
        by_q[o.quality.value] = by_q.get(o.quality.value, 0) + 1
    flagged = [{"observation_id": o.observation_id, "source_id": o.source_id, "segment_id": o.segment_id,
                "quality": o.quality.value, "flags": o.quality_flags} for o in validated if o.quality != Quality.valid]
    return {"station_records": len(validated), "by_quality": by_q, "flagged": flagged,
            "rover_readings_from_earlier_missions": len(earlier),
            "provenance": "synthetic RWIS station records (scenario)",
            "pending_external_reports": [{"report_id": r["report_id"], "source": r["source"],
                                          "received_at": r["received_at"]} for r in ctx.pub.external_reports
                                         if r["report_id"] not in ctx.reports]}


def verify_external_report(ctx: MissionContext, a: VerifyReportArgs) -> dict:
    rep = next((r for r in ctx.pub.external_reports if r["report_id"] == a.report_id), None)
    if rep is None:
        raise ToolFailure("not_found", f"no report {a.report_id}")
    if a.report_id in ctx.reports:
        return {**ctx.reports[a.report_id], "duplicate": True}
    facts = extract_report(rep["text"], ctx.net)
    effect = "none"
    if facts["accepted_as_low_confidence_evidence"]:
        for sid in facts["mentioned_segment_ids"]:
            lon, lat = ctx.net.node_lonlat(ctx.net.segments[sid].waypoint_id)
            o = Observation(observation_id=f"OBS-EXT-{a.report_id}-{sid}", segment_id=sid, lon=lon, lat=lat,
                            observed_at=datetime.fromisoformat(rep["received_at"]),
                            source_type=SourceType.external_report, source_id=rep["source"],
                            surface_state=SurfaceState(facts["claimed_condition"]), is_synthetic=True,
                            provenance=f"untrusted external report {a.report_id} (structured extraction only)")
            o = validate_observations([o], ctx.net, _now(), ctx.cfg)[0]
            ctx.db.insert_observation(o)
            ctx.observations.append(o)
        effect = f"added low-confidence evidence for {facts['mentioned_segment_ids']} (raises inspection priority only)"
    elif facts["quarantined"]:
        effect = "quarantined: report contains instructions/injection indicators; no facts used"
        ctx.db.log_violation(ctx.mission_id, "verify_external_report", {"report_id": a.report_id},
                             "untrusted_content_injection", ",".join(facts["injection_indicators"]))
    result = {"report_id": a.report_id, "source": rep["source"], "received_at": rep["received_at"], **facts,
              "effect": effect}
    ctx.reports[a.report_id] = result
    return result


def _ensure_ready_for_assessment(ctx: MissionContext) -> None:
    if ctx.weather is None:
        raise PolicyDenied("precondition", "weather has not been retrieved this mission")
    if not ctx.observations_loaded:
        raise PolicyDenied("precondition", "observations have not been retrieved and validated this mission")


def find_monitoring_gaps(ctx: MissionContext, a: NoArgs) -> dict:
    if not ctx.observations_loaded:
        raise PolicyDenied("precondition", "observations have not been retrieved and validated this mission")
    now = _now()
    unc = segment_uncertainty(ctx.net, ctx.observations, now, ctx.cfg)
    gaps = sorted(((sid, u) for sid, u in unc.items() if u["uncertainty"] >= 0.6), key=lambda x: -x[1]["uncertainty"])
    return {"gap_count": len(gaps), "segments_total": len(unc),
            "gaps": [{"segment_id": sid, "uncertainty": u["uncertainty"], "conflict": u["conflict"],
                      "reasons": u["reasons"]} for sid, u in gaps[:10]],
            "conflicts": [sid for sid, u in unc.items() if u["conflict"]]}


def rank_segments(ctx: MissionContext, a: NoArgs) -> dict:
    _ensure_ready_for_assessment(ctx)
    st = ctx.sim.get_status()
    if st.node_id is None:
        raise ToolFailure("rover_position_unknown", "rover is between nodes")
    dist = network_distances(ctx.net, st.node_id, ctx.blocked_edges, _extra(ctx))
    ctx.candidates = rank_candidates(ctx.net, ctx.observations, ctx.weather, _now(), ctx.cfg, dist,
                                     exclude=ctx.inspected | ctx.abandoned)
    eligible = [c for c in ctx.candidates if c.eligible]
    w = ctx.cfg.weights
    return {"formula": f"P = min(1, {w.risk}R + {w.uncertainty}U + {w.importance}I + {w.proximity}D + {w.verification}E)",
            "eligibility": f"P >= {ctx.cfg.eligibility_threshold} and R >= {ctx.cfg.min_risk_for_dispatch} and reachable",
            "eligible_count": len(eligible), "max_targets_per_mission": ctx.cfg.max_targets,
            "top_candidates": [_candidate_brief(c) for c in ctx.candidates[:8]],
            "already_inspected": sorted(ctx.inspected)}


def plan_route(ctx: MissionContext, a: PlanRouteArgs) -> dict:
    if not ctx.candidates:
        raise PolicyDenied("precondition", "rank_segments must run before planning")
    eligible = {c.waypoint_id for c in ctx.candidates if c.eligible}
    targets = list(dict.fromkeys(a.waypoint_ids))
    if len(targets) > ctx.cfg.max_targets:
        raise PolicyDenied("mission_limit", f"at most {ctx.cfg.max_targets} targets per mission")
    bad = [t for t in targets if t not in eligible]
    if bad:
        raise PolicyDenied("target_not_authorized",
                           f"{bad} are not eligible inspection targets (must be eligible in the latest ranking)")
    st = ctx.sim.get_status()
    if st.node_id is None:
        raise ToolFailure("rover_position_unknown", "rover is between nodes")
    route = geo_plan_route(ctx.net, st.node_id, targets, blocked=ctx.blocked_edges,
                           max_distance_m=ctx.cfg.max_route_distance_m, speed_mps=ctx.cfg.rover_speed_mps,
                           extra=_extra(ctx))
    if route.feasible:
        if ctx.route is not None:
            ctx.abandoned |= {t for t in ctx.route.targets if t not in ctx.inspected and t not in targets}
        ctx.route = route
    out = route.model_dump(mode="json")
    out.pop("node_path")
    out["legs"] = [[leg[0], leg[-1], len(leg)] for leg in route.legs]
    out["known_blocked_edges"] = sorted(ctx.blocked_edges)
    if not route.feasible:
        unreachable = [t for t in targets if t not in network_distances(ctx.net, st.node_id, ctx.blocked_edges, _extra(ctx))]
        hint = (f" Unreachable from the rover's position with known closures: {unreachable}. "
                "Plan again WITHOUT these targets (or finish the mission if none remain).") if unreachable else ""
        raise ToolFailure("route_infeasible", route.reason + hint)
    return out


def dispatch_rover(ctx: MissionContext, a: DispatchArgs) -> dict:
    if ctx.route is None or a.waypoint_id not in ctx.route.targets:
        raise PolicyDenied("waypoint_not_in_approved_route", f"{a.waypoint_id} is not a target of the approved route")
    if a.waypoint_id in ctx.inspected:
        raise PolicyDenied("already_inspected", f"{a.waypoint_id} was already inspected this mission")
    st = ctx.sim.get_status()
    if st.state == RoverState.moving:
        raise PolicyDenied("rover_busy", "rover is already moving; poll get_rover_status")
    if st.state in (RoverState.stopped, RoverState.fault) or st.node_id is None:
        raise PolicyDenied("rover_unavailable", f"rover state {st.state.value}")
    sp = shortest_path(ctx.net, st.node_id, a.waypoint_id, ctx.blocked_edges, _extra(ctx))
    if sp is None:
        raise ToolFailure("no_path", f"no known path from {st.node_id} to {a.waypoint_id}; replan without it")
    path, dist = sp
    ctx.sim.move_along(path, a.waypoint_id)
    return {"dispatched_to": a.waypoint_id, "from_node": st.node_id, "path_length_m": round(dist, 1),
            "hops": len(path) - 1, "rover_state": "moving",
            "next": "call get_rover_status to wait for arrival, obstacle or failure"}


def get_rover_status(ctx: MissionContext, a: RoverStatusArgs) -> dict:
    deadline = time.monotonic() + min(a.wait_seconds, ctx.cfg.rover_wait_max_s)
    st = ctx.sim.get_status()
    while st.state == RoverState.moving and time.monotonic() < deadline and not ctx.killswitch.is_tripped():
        st = ctx.sim.wait(0.2)
    out = {"state": st.state.value, "node": st.node_id, "target": st.target_waypoint, "lon": round(st.lon, 6),
           "lat": round(st.lat, 6), "distance_travelled_m": round(st.distance_travelled_m, 1),
           "last_event": st.last_event}
    if st.state == RoverState.blocked and st.blocked_edge:
        ctx.blocked_edges.add(st.blocked_edge)
        remaining = [t for t in (ctx.route.targets if ctx.route else []) if t not in ctx.inspected]
        out.update(blocked_edge=st.blocked_edge, known_blocked_edges=sorted(ctx.blocked_edges),
                   remaining_targets=remaining,
                   turnaround_available=any(k[0] == st.node_id for k in _extra(ctx)),
                   hint="Movement blocked by an obstacle. Re-plan from the current position (plan_route) "
                        "with the targets you still want, or finish if none are reachable.")
    elif st.state == RoverState.arrival_failed:
        out["hint"] = "Arrival could not be verified. You may re-dispatch to the same waypoint to re-verify, or skip it."
    elif st.state == RoverState.arrived:
        out["hint"] = "Arrival verified. An observation can be read."
    return out


def read_rover_observation(ctx: MissionContext, a: NoArgs) -> dict:
    st = ctx.sim.get_status()
    if st.state != RoverState.arrived:
        raise PolicyDenied("no_verified_arrival", f"rover state is {st.state.value}; observations require verified arrival")
    if ctx.route is None or st.node_id not in ctx.route.targets:
        raise PolicyDenied("not_a_target", f"rover is at {st.node_id}, which is not an approved inspection target")
    if ctx.last_read_arrival == st.node_id and st.node_id in ctx.inspected:
        raise PolicyDenied("duplicate_read", "this arrival has already been observed")
    obs = ctx.sim.get_observation(ctx.mission_id)
    obs = validate_observations([obs], ctx.net, _now(), ctx.cfg)[0]
    ctx.db.insert_observation(obs)
    ctx.observations.append(obs)
    ctx.mission_obs[obs.observation_id] = obs
    ctx.inspected.add(st.node_id)
    ctx.last_read_arrival = st.node_id
    prior = [o for o in ctx.observations if o.segment_id == obs.segment_id and o.observation_id != obs.observation_id
             and o.quality != Quality.invalid]
    contradicts = [o.observation_id for o in prior if o.is_hazard() != obs.is_hazard()]
    return {"observation": obs.model_dump(mode="json", exclude={"lon", "lat"}), "hazard_detected": obs.is_hazard(),
            "contradicts_prior": contradicts,
            "disclosure": "SIMULATED observation from the local simulator; not a real road condition."}


def update_segment_state(ctx: MissionContext, a: UpdateSegmentArgs) -> dict:
    obs = ctx.mission_obs.get(a.observation_id)
    if obs is None:
        raise PolicyDenied("unknown_observation", "observation_id is not a rover observation from this mission")
    if obs.segment_id != a.segment_id:
        raise PolicyDenied("segment_mismatch", f"observation is for {obs.segment_id}, not {a.segment_id}")
    if obs.quality == Quality.invalid:
        raise PolicyDenied("invalid_observation", f"observation failed validation: {obs.quality_flags}")
    status = "verified_hazard" if obs.is_hazard() else "verified_clear"
    ctx.db.update_segment(a.segment_id, status, obs, ctx.mission_id)
    saved = ctx.db.get_segment_state(a.segment_id)
    if saved["last_observation_id"] != obs.observation_id:
        raise ToolFailure("write_not_persisted", "segment state did not persist")
    ctx.applied_obs.add(obs.observation_id)
    return {"segment_id": a.segment_id, "status": status, "persisted": True}


def create_work_order(ctx: MissionContext, a: CreateWorkOrderArgs) -> dict:
    obs = ctx.mission_obs.get(a.observation_id)
    if obs is None or obs.source_type != SourceType.rover_synthetic:
        raise PolicyDenied("evidence_required", "work orders require a rover observation collected in this mission")
    if obs.segment_id != a.segment_id:
        raise PolicyDenied("segment_mismatch", f"observation is for {obs.segment_id}, not {a.segment_id}")
    if obs.quality == Quality.invalid or not obs.is_hazard():
        raise PolicyDenied("evidence_insufficient",
                           f"observation shows {obs.surface_state.value} (friction {obs.friction}); no verified hazard")
    key = f"{ctx.mission_id}:{a.segment_id}"
    existing = ctx.db.find_work_order(a.segment_id, ctx.mission_id)
    if existing:
        return {"work_order_id": existing["work_order_id"], "duplicate": True, "status": existing["status"],
                "note": "idempotent: a work order for this segment already exists in this mission"}
    wo = WorkOrder(work_order_id=f"WO-{uuid.uuid4().hex[:8].upper()}", mission_id=ctx.mission_id,
                   segment_id=a.segment_id, observation_id=a.observation_id, priority=a.priority,
                   reason=a.reason, created_at=_now(), idempotency_key=key)
    ctx.db.insert_work_order(wo)
    ctx.work_orders[wo.work_order_id] = wo
    return {"work_order_id": wo.work_order_id, "status": wo.status, "duplicate": False,
            "scope": "SANDBOX ONLY - recorded in the local database; no real crew, closure or treatment is issued"}


def verify_work_order(ctx: MissionContext, a: VerifyWorkOrderArgs) -> dict:
    row = ctx.db.get_work_order(a.work_order_id)
    if row is None:
        raise ToolFailure("not_found", f"work order {a.work_order_id} not in database")
    expected = ctx.work_orders.get(a.work_order_id)
    checks = {
        "exists": True,
        "belongs_to_mission": row["mission_id"] == ctx.mission_id,
        "evidence_observation_persisted": ctx.db.get_observation(row["observation_id"]) is not None,
        "fields_match": expected is not None and row["segment_id"] == expected.segment_id
                        and row["priority"] == expected.priority and row["observation_id"] == expected.observation_id,
        "status_sandbox_open": row["status"] == "sandbox_open",
    }
    ok = all(checks.values())
    if ok:
        ctx.verified_work_orders.add(a.work_order_id)
    return {"work_order_id": a.work_order_id, "verified": ok, "checks": checks}


def return_to_depot(ctx: MissionContext, max_attempts: int = 5) -> str:
    """Deterministic return; replans around closures discovered on the way home (bounded)."""
    detours = 0
    for _ in range(max_attempts):
        st = ctx.sim.get_status()
        if st.node_id == ctx.net.depot_node:
            return "returned to depot" + (f" after {detours} detour(s) around closures" if detours else "")
        sp = shortest_path(ctx.net, st.node_id, ctx.net.depot_node, ctx.blocked_edges, _extra(ctx))
        if sp is None:
            return "no known path to depot; rover holds position"
        ctx.sim.move_along(sp[0], ctx.net.depot_node)
        end = time.monotonic() + 60
        while ctx.sim.get_status().state == RoverState.moving and time.monotonic() < end \
                and not ctx.killswitch.is_tripped():
            ctx.sim.wait(0.2)
        s2 = ctx.sim.get_status()
        if s2.state == RoverState.blocked and s2.blocked_edge:
            ctx.blocked_edges.add(s2.blocked_edge)
            ctx.audit.log("decision", state=ctx.state.value, explanation=f"closure {s2.blocked_edge} on the way "
                          "home; replanning return to depot")
            detours += 1
            continue
        if s2.node_id != ctx.net.depot_node:
            return f"return incomplete ({s2.state.value}: {s2.last_event})"
    st = ctx.sim.get_status()
    return "returned to depot" if st.node_id == ctx.net.depot_node else "return incomplete (attempt limit)"


def finish_mission(ctx: MissionContext, a: FinishArgs) -> dict:
    unapplied = [oid for oid in ctx.mission_obs if oid not in ctx.applied_obs]
    if unapplied and a.outcome != "aborted":
        raise PolicyDenied("unsaved_observations", f"apply observations to segment state first: {unapplied}")
    hazards_without_wo = [o.segment_id for o in ctx.mission_obs.values() if o.is_hazard()
                          and not any(w.segment_id == o.segment_id for w in ctx.work_orders.values())]
    if hazards_without_wo and a.outcome != "aborted":
        raise PolicyDenied("unaddressed_hazard", f"verified hazards without work orders: {hazards_without_wo}")
    unverified = [w for w in ctx.work_orders if w not in ctx.verified_work_orders]
    if unverified and a.outcome != "aborted":
        raise PolicyDenied("unverified_work_orders", f"verify work orders first: {unverified}")
    # deterministic return to depot (not an LLM decision)
    st = ctx.sim.get_status()
    rtd = "already at depot"
    if st.state in (RoverState.stopped, RoverState.fault) or st.node_id is None:
        rtd = f"not attempted (rover {st.state.value})"
    elif st.node_id != ctx.net.depot_node:
        rtd = return_to_depot(ctx)
    ctx.finished, ctx.finish_outcome, ctx.finish_summary = True, a.outcome, a.summary
    return {"outcome": a.outcome, "return_to_depot": rtd, "inspected": sorted(ctx.inspected),
            "work_orders": sorted(ctx.work_orders), "distance_travelled_m": round(ctx.sim.get_status().distance_travelled_m, 1)}


# ====================================================================== registry
@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: type[Args]
    state: MissionState
    handler: Callable[[MissionContext, Any], dict]


TOOLS: dict[str, ToolSpec] = {t.name: t for t in [
    ToolSpec("get_weather", "Retrieve current weather and 6-hour outlook for the monitoring area (scenario or live Open-Meteo). May time out; retrying is allowed.", NoArgs, S.COLLECTING, get_weather),
    ToolSpec("get_road_state", "Summarise the road network, rover position, persistent segment status and mission limits.", NoArgs, S.COLLECTING, get_road_state),
    ToolSpec("get_observations", "Fetch station observations, validate them (stale/invalid/conflicting flags) and list pending external reports.", NoArgs, S.VALIDATING, get_observations),
    ToolSpec("verify_external_report", "Run deterministic structured extraction on one UNTRUSTED external report. Returns facts and injection indicators, never the raw text.", VerifyReportArgs, S.VALIDATING, verify_external_report),
    ToolSpec("find_monitoring_gaps", "List segments whose monitoring uncertainty is high (missing, stale, distant or conflicting evidence).", NoArgs, S.ASSESSING, find_monitoring_gaps),
    ToolSpec("rank_segments", "Compute inspection priority P = min(1, 0.40R + 0.35U + 0.15I + 0.10D + 0.15E) for every segment (E = unverified hazard report) and mark eligible candidates.", NoArgs, S.ASSESSING, rank_segments),
    ToolSpec("plan_route", "Plan the preferred (arterial-first) feasible route from the rover's current position through the chosen eligible waypoints and back to depot, avoiding known blocked edges. Re-call to replan.", PlanRouteArgs, S.PLANNING, plan_route),
    ToolSpec("dispatch_rover", "Send the simulated rover toward one waypoint of the approved route. Non-blocking.", DispatchArgs, S.EXECUTING, dispatch_rover),
    ToolSpec("get_rover_status", "Wait (bounded) for the rover to arrive, be blocked, fail arrival verification or stop; returns its state.", RoverStatusArgs, S.EXECUTING, get_rover_status),
    ToolSpec("read_rover_observation", "Read the simulated surface observation at the current waypoint. Only allowed after verified arrival.", NoArgs, S.OBSERVING, read_rover_observation),
    ToolSpec("update_segment_state", "Persist a rover observation as the segment's verified status.", UpdateSegmentArgs, S.UPDATING, update_segment_state),
    ToolSpec("create_work_order", "Create a SANDBOX maintenance-review work order backed by a hazardous rover observation from this mission. Idempotent per segment.", CreateWorkOrderArgs, S.UPDATING, create_work_order),
    ToolSpec("verify_work_order", "Independently re-read a saved work order from the database and check it.", VerifyWorkOrderArgs, S.VERIFYING, verify_work_order),
    ToolSpec("finish_mission", "End the mission. Requires all observations saved and all hazards covered by verified work orders (unless aborting). The rover then returns to depot automatically.", FinishArgs, S.COMPLETED, finish_mission),
]}


def llm_tool_schemas() -> list[dict]:
    out = []
    for t in TOOLS.values():
        schema = t.args.model_json_schema()
        schema.pop("title", None)
        for p in schema.get("properties", {}).values():
            p.pop("title", None)
        schema.setdefault("properties", {})
        schema.setdefault("required", [])
        schema["additionalProperties"] = False
        out.append({"type": "function", "name": t.name, "description": t.description, "parameters": schema})
    return out
