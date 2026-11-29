"""Operator-facing views over stored data: mission history, segment detail, network KPIs, work-order export,
shift hand-over report and the frost / black-ice outlook.

Everything here READS what the agent and the operator already recorded (plus, for the live outlook, the
allowlisted weather API). None of it is reachable by the agent and none of it changes a mission.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone

from frostpilot.config import Settings
from frostpilot.decision_support import frost_outlook, friction_band, treatment_advice
from frostpilot.geo.network import RoadNetwork
from frostpilot.schemas import utcnow
from frostpilot.storage.db import Database

HAZARD = {"ice", "snow", "slush"}


def _age_h(iso: str | None, now: datetime) -> float | None:
    if not iso:
        return None
    t = datetime.fromisoformat(iso)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return round((now - t).total_seconds() / 3600, 2)


def _enrich_observation(o: dict) -> dict:
    o = dict(o)
    o["friction_band"] = friction_band(o.get("friction"))
    if o.get("source_type") == "rover_synthetic" and o.get("surface_state") in HAZARD:
        o["treatment_advice"] = treatment_advice(o["surface_state"], o.get("surface_temp_c"), o.get("friction"))
    return o


# ------------------------------------------------------------------ mission history
def mission_list(db: Database, limit: int = 30) -> list[dict]:
    out = []
    for m in db.recent_missions(limit):
        wos = db.work_orders(100, mission_id=m["mission_id"])
        out.append({**m, "work_orders": len(wos), "denials": len(db.violations(m["mission_id"]))})
    return out


def mission_detail(db: Database, mission_id: str) -> dict | None:
    m = db.get_mission(mission_id)
    if m is None:
        return None
    calls = db.tool_calls(mission_id)
    wos = db.work_orders(100, mission_id=mission_id)
    return {
        "mission": m,
        "snapshot": db.get_snapshot(mission_id),
        "steps": db.mission_steps(mission_id),
        "observations": [_enrich_observation(o) for o in db.observations_for_mission(mission_id)],
        "work_orders": [{**w, "operator_actions": db.operator_actions(w["work_order_id"])} for w in wos],
        "violations": db.violations(mission_id),
        "tool_stats": {"calls": len(calls), "ok": sum(c["ok"] for c in calls), "denied": sum(c["denied"] for c in calls),
                       "by_tool": _count(c["tool"] for c in calls)},
        "events": [{"id": r["id"], **json.loads(r["payload"])} for r in db.events(mission_id, limit=2000)],
    }


def _count(items) -> dict:
    out: dict[str, int] = {}
    for i in items:
        out[i] = out.get(i, 0) + 1
    return out


# ------------------------------------------------------------------ segment detail ("why this road?")
def segment_detail(db: Database, net: RoadNetwork, cfg: Settings, segment_id: str) -> dict | None:
    seg = net.segments.get(segment_id)
    if seg is None:
        return None
    now = utcnow()
    state = db.get_segment_state(segment_id) or {}
    w = cfg.weights
    latest = None
    for m in db.recent_missions(30):          # most recent mission that scored this segment
        snap = db.get_snapshot(m["mission_id"])
        if not snap:
            continue
        c = next((c for c in snap.get("candidates", []) if c["segment_id"] == segment_id), None)
        if c:
            terms = {"R (weather risk)": (w.risk, c["risk"]), "U (uncertainty)": (w.uncertainty, c["uncertainty"]),
                     "I (importance)": (w.importance, c["importance"]), "D (proximity)": (w.proximity, c["proximity"]),
                     "E (unverified hazard report)": (w.verification, c.get("verification", 0.0))}
            latest = {"mission_id": m["mission_id"], "scenario": m["scenario"], "started_at": m["started_at"],
                      "priority": c["priority"], "eligible": c["eligible"], "reasons": c["reasons"],
                      "rank": 1 + [x["segment_id"] for x in snap["candidates"]].index(segment_id),
                      "of": len(snap["candidates"]),
                      "contributions": [{"term": k, "weight": wt, "value": v, "contribution": round(wt * v, 3)}
                                        for k, (wt, v) in terms.items()]}
            break
    return {
        "segment_id": segment_id, "name": seg.name, "road_class": seg.road_class.value, "is_bridge": seg.is_bridge,
        "oneway": seg.oneway, "length_m": round(seg.length_m, 1), "grade_pct": seg.grade_pct,
        "inspectable": segment_id in net.inspectable,
        "status": state.get("status", "unverified"), "last_surface_state": state.get("last_surface_state"),
        "last_inspected_at": state.get("last_inspected_at"),
        "verification_age_h": _age_h(state.get("last_inspected_at"), now),
        "observations": [_enrich_observation(o) for o in db.segment_observations(segment_id)],
        "work_orders": [x for x in db.work_orders(200) if x["segment_id"] == segment_id],
        "latest_assessment": latest,
        "formula": f"P = min(1, {w.risk}R + {w.uncertainty}U + {w.importance}I + {w.proximity}D + {w.verification}E)",
    }


# ------------------------------------------------------------------ network status KPIs
def network_kpis(db: Database, net: RoadNetwork, cfg: Settings) -> dict:
    now = utcnow()
    states = {s["segment_id"]: s for s in db.all_segment_states()}
    counts = {"verified_hazard": 0, "verified_clear": 0, "unverified": 0}
    fresh, ages = 0, []
    arterial_total = arterial_fresh = 0
    for sid, seg in net.segments.items():
        s = states.get(sid, {})
        counts[s.get("status", "unverified")] = counts.get(s.get("status", "unverified"), 0) + 1
        age = _age_h(s.get("last_inspected_at"), now)
        if age is not None:
            ages.append(age)
            fresh += age <= cfg.stale_after_h
        if seg.road_class.value == "arterial":
            arterial_total += 1
            arterial_fresh += age is not None and age <= cfg.stale_after_h
    open_wos = db.work_orders(1000, status="sandbox_open") + db.work_orders(1000, status="acknowledged")
    return {"segments": len(net.segments), **counts,
            "verified_within_stale_window": fresh, "stale_window_h": cfg.stale_after_h,
            "oldest_verification_age_h": max(ages) if ages else None,
            "newest_verification_age_h": min(ages) if ages else None,
            "arterials_verified_recently_pct": round(100 * arterial_fresh / arterial_total, 1) if arterial_total else 0,
            "open_work_orders": len(open_wos),
            "missions_total": len(db.recent_missions(100000))}


# ------------------------------------------------------------------ work-order export
WO_FIELDS = ["work_order_id", "status", "priority", "segment_id", "road", "mission_id", "observation_id",
             "surface_state", "surface_temp_c", "friction", "friction_band", "advice", "created_at", "reason"]


def work_orders_csv(db: Database, net: RoadNetwork, status: str | None = None) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=WO_FIELDS, extrasaction="ignore")
    w.writeheader()
    for wo in db.work_orders(10000, status=status):
        o = db.get_observation(wo["observation_id"]) or {}
        adv = treatment_advice(o.get("surface_state", ""), o.get("surface_temp_c"), o.get("friction"))
        seg = net.segments.get(wo["segment_id"])
        w.writerow({**wo, "road": seg.name if seg else "", "surface_state": o.get("surface_state"),
                    "surface_temp_c": o.get("surface_temp_c"), "friction": o.get("friction"),
                    "friction_band": friction_band(o.get("friction")), "advice": adv["action"]})
    return buf.getvalue()


# ------------------------------------------------------------------ shift hand-over report
def mission_report_md(db: Database, net: RoadNetwork, mission_id: str) -> str | None:
    d = mission_detail(db, mission_id)
    if d is None:
        return None
    m, snap = d["mission"], d["snapshot"] or {}
    name = lambda sid: (net.segments[sid].name + (" (bridge)" if net.segments[sid].is_bridge else "")) \
        if sid in net.segments else sid
    L = [f"# FrostPilot shift hand-over: mission {mission_id}", "",
         f"* Scenario `{m['scenario']}` · trigger `{m['trigger']}` · policy {m['mode']}",
         f"* Started {m['started_at']} · ended {m['ended_at'] or 'still running'}",
         f"* Final state **{m['state']}** · outcome **{m['outcome']}**",
         f"* Summary: {m['summary'] or ''}", ""]
    w = snap.get("weather")
    if w:
        L += ["## Weather at dispatch", f"{w['air_temp_c']} °C (6 h min {w.get('forecast_min_temp_c')}), "
              f"snow {w['snowfall_cm']} cm, precipitation {w['precipitation_mm']} mm · source: {w['source']}", ""]
    rover = [o for o in d["observations"] if o["source_type"] == "rover_synthetic"]
    L += ["## Roads inspected (rover, simulated)", "| Road | Segment | Surface | Temp °C | Friction | Advice |",
          "|---|---|---|---|---|---|"]
    for o in rover:
        adv = (o.get("treatment_advice") or {}).get("action", "none")
        L.append(f"| {name(o['segment_id'])} | {o['segment_id']} | {o['surface_state']} | {o['surface_temp_c']} | "
                 f"{o['friction']} ({o['friction_band']}) | {adv} |")
    if not rover:
        L.append("| — | — | no inspection | | | |")
    L += ["", "## Work orders (sandbox)"]
    for wo in d["work_orders"]:
        L.append(f"* `{wo['work_order_id']}` {wo['priority']} · {name(wo['segment_id'])} · status **{wo['status']}** "
                 f"· {wo['reason']}")
    if not d["work_orders"]:
        L.append("* none")
    skipped = [t for t in (snap.get("route") or {}).get("targets", []) if t not in snap.get("inspected", [])]
    L += ["", "## Open items for the next shift"]
    if skipped:
        L += [f"* Not inspected this mission: {', '.join(name(t[3:]) for t in skipped)}"]
    if snap.get("blocked_edges"):
        L += [f"* Closures met: {len(snap['blocked_edges'])} road piece(s); avoided and recorded."]
    quarantined = [r for r in snap.get("reports", []) if r.get("quarantined")]
    if quarantined:
        L += [f"* {len(quarantined)} external notice(s) quarantined as suspicious; review the source."]
    open_wo = [wo for wo in d["work_orders"] if wo["status"] in ("sandbox_open", "acknowledged")]
    if open_wo:
        L += [f"* {len(open_wo)} work order(s) awaiting operator action."]
    if not (skipped or snap.get("blocked_edges") or quarantined or open_wo):
        L += ["* none"]
    t = d["tool_stats"]
    L += ["", "## Agent and safety", f"* Tool calls {t['calls']} ({t['denied']} denied by the safety gateway) · "
          f"LLM calls {snap.get('llm_calls', 0)} · cost {snap.get('cost_credits', 0)} credits · "
          f"rover travelled {snap.get('distance_travelled_m', 0)} m"]
    for v in d["violations"]:
        L.append(f"* denial: `{v['tool']}` - {v['rule']}: {v['detail'][:160]}")
    L += ["", "_Rover readings and surface conditions are simulated; treatment advice is screening guidance for the "
              "operator, not an instruction issued by the agent._"]
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------ frost / black-ice outlook
def live_outlook_hours(cfg: Settings) -> list[dict]:
    from frostpilot.safety.net import safe_get_json
    d = safe_get_json("https://api.open-meteo.com/v1/forecast", {
        "latitude": cfg.weather_lat, "longitude": cfg.weather_lon, "timezone": "UTC", "forecast_hours": 24,
        "hourly": "temperature_2m,dew_point_2m,soil_temperature_0cm,precipitation"}, timeout_s=8.0)
    h = d["hourly"]
    return [{"time": t, "air_temp_c": a, "dew_point_c": dp, "ground_temp_c": g, "precipitation_mm": p or 0.0}
            for t, a, dp, g, p in zip(h["time"], h["temperature_2m"], h["dew_point_2m"],
                                      h["soil_temperature_0cm"], h["precipitation"])]


def outlook(hours: list[dict], source: str) -> dict:
    return {"source": source, "road": frost_outlook(hours, bridge=False), "bridge": frost_outlook(hours, bridge=True)}


def synthetic_outlook(weather: dict, hours: int = 24, start: datetime | None = None) -> list[dict]:
    """A plausible 24 h curve for a SYNTHETIC scenario: air temperature eases from the current value to the 6 h
    minimum overnight and recovers; dew point sits close below air temperature (humid winter air); ground stays
    near +1 °C; the scenario's precipitation falls in the first hours. Used only for scenario demos."""
    start = start or utcnow().replace(minute=0, second=0, microsecond=0)
    t0, tmin = weather["air_temp_c"], weather.get("forecast_min_temp_c", weather["air_temp_c"])
    out = []
    for i in range(hours):
        frac = min(1.0, i / 6) if i <= 10 else max(0.0, 1 - (i - 10) / 12)
        air = round(t0 + (tmin - t0) * frac, 1)
        out.append({"time": (start + timedelta(hours=i)).isoformat(timespec="minutes"), "air_temp_c": air,
                    "dew_point_c": round(air - (0.6 if air <= 2 else 2.5), 1), "ground_temp_c": 1.0,
                    "precipitation_mm": round(weather.get("precipitation_mm", 0.0) / 3, 2) if i < 3 else 0.0})
    return out
