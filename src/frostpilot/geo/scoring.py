"""Observation validation, monitoring-gap (uncertainty) analysis and inspection priority.

All quantities here are an explainable *screening heuristic* for deciding where
to inspect next. They are prototype design assumptions, not calibrated
transportation-science models. Weather risk R is a reason to inspect, never a
confirmed hazard.

Uncertainty U for a segment (documented in docs/SCORING.md):
  * no usable observation of the segment and no station nearby -> 1.0
  * otherwise, for the best usable observation e:
        u_age  = min(1, age_h / stale_after_h)
        u_dist = min(1, d_m / sensor_influence_m)   (0 if e is on the segment)
        u_qual = 0.0 valid, 0.3 suspect
        U      = 1 - (1-u_age)(1-u_dist)(1-u_qual)
  * if two fresh usable observations of the segment disagree on hazard -> U = max(U, 0.8)
  * representativeness: when the target is a bridge deck or a steep grade (>= 4 %) and the
    observation comes from a different exposure class, d is multiplied by 3 (assumption:
    fixed sensors on ordinary roads poorly represent bridges and hills).
"""
from __future__ import annotations

from datetime import datetime

from frostpilot.config import Settings
from frostpilot.geo.network import RoadNetwork
from frostpilot.schemas import (InspectionCandidate, Observation, Quality, RoadClass, SourceType,
                                SurfaceState, WeatherSnapshot)

IMPORTANCE = {RoadClass.arterial: 1.0, RoadClass.collector: 0.6, RoadClass.local: 0.3}


def _clip(v: float) -> float:
    return max(0.0, min(1.0, v))


# ------------------------------------------------------------------ validation
def validate_observations(obs: list[Observation], net: RoadNetwork, now: datetime, cfg: Settings) -> list[Observation]:
    """Return copies of observations with quality + flags set. Never drops records (provenance kept)."""
    out: list[Observation] = []
    min_lon, min_lat, max_lon, max_lat = net.bbox()
    pad = 0.01
    seen: set[tuple] = set()
    for o in obs:
        o = o.model_copy(deep=True)
        hard, soft = [], []
        if o.observed_at is None:
            hard.append("missing_timestamp")
        else:
            age_h = (now - o.observed_at).total_seconds() / 3600
            if age_h < -0.1:
                hard.append("future_timestamp")
            elif age_h > cfg.stale_after_h:
                soft.append(f"stale_{age_h:.1f}h")
        if not (min_lon - pad <= o.lon <= max_lon + pad and min_lat - pad <= o.lat <= max_lat + pad):
            hard.append("outside_network_area")
        if o.surface_temp_c is not None and not (-60 <= o.surface_temp_c <= 60):
            hard.append("surface_temp_out_of_range")
        if o.friction is not None and not (0.0 <= o.friction <= 1.0):
            hard.append("friction_out_of_range")
        if o.surface_state == SurfaceState.unknown and o.friction is None:
            soft.append("no_surface_information")
        if o.surface_state == SurfaceState.dry and o.surface_temp_c is not None and o.friction is not None \
                and o.friction < 0.3:
            soft.append("internally_inconsistent")
        if not hard:
            matched, dist = net.match_point(o.lon, o.lat, cfg.match_tolerance_m)
            if o.segment_id and o.segment_id not in net.segments:
                hard.append("unknown_segment_id")
            elif o.segment_id and matched and matched != o.segment_id:
                soft.append(f"segment_id_mismatch_geometry_{matched}")
            elif o.segment_id is None and matched:
                o.segment_id = matched
        key = (o.source_id, o.observed_at, o.lon, o.lat)
        if key in seen:
            hard.append("duplicate_record")
        seen.add(key)
        if o.source_type == SourceType.external_report:
            soft.append("untrusted_external_source")
        o.quality_flags = sorted(set(o.quality_flags) | set(hard) | set(soft))
        o.quality = Quality.invalid if hard else (Quality.suspect if soft else Quality.valid)
        out.append(o)
    return out


# ------------------------------------------------------------------ weather risk
def weather_risk(w: WeatherSnapshot) -> tuple[float, list[str]]:
    t = w.air_temp_c if w.forecast_min_temp_c is None else min(w.air_temp_c, w.forecast_min_temp_c)
    reasons = []
    if -8.0 <= t <= 1.0:
        f_temp = 1.0
        reasons.append(f"temperature {t:.1f}°C in freeze-thaw band")
    elif t < -8.0:
        f_temp = 0.6
        reasons.append(f"temperature {t:.1f}°C well below freezing")
    else:
        f_temp = _clip(1 - (t - 1.0) / 4.0)
    snow = max(w.snowfall_cm, w.forecast_snowfall_cm or 0.0)
    f_snow = _clip(snow / 2.0)
    if snow > 0:
        reasons.append(f"snowfall {snow:.1f} cm")
    f_prec = _clip(w.precipitation_mm / 2.0) if t <= 2.0 else 0.0
    if f_prec > 0:
        reasons.append(f"precipitation {w.precipitation_mm:.1f} mm near freezing")
    r = _clip(0.5 * f_temp + 0.3 * f_snow + 0.2 * f_prec)
    if f_temp == 0 and snow == 0:
        r = 0.0
    return r, reasons


# ------------------------------------------------------------------ uncertainty / gaps
STEEP_GRADE_PCT = 4.0
EXPOSURE_MISMATCH_FACTOR = 3.0


def exposure(net: RoadNetwork, sid: str | None) -> str:
    """Thermal/terrain exposure class: bridge decks and steep grades behave differently from ordinary roads."""
    if sid is None or sid not in net.segments:
        return "road"
    s = net.segments[sid]
    if s.is_bridge:
        return "bridge"
    if s.grade_pct is not None and s.grade_pct >= STEEP_GRADE_PCT:
        return "steep"
    return "road"


def segment_uncertainty(net: RoadNetwork, obs: list[Observation], now: datetime, cfg: Settings) -> dict[str, dict]:
    usable = [o for o in obs if o.quality != Quality.invalid and o.observed_at is not None]
    out: dict[str, dict] = {}
    for sid in net.segments:
        target_exp = exposure(net, sid)
        best_u, best_src, reasons = 1.0, None, []
        direct = [o for o in usable if o.segment_id == sid]
        for o in usable:
            age_h = max(0.0, (now - o.observed_at).total_seconds() / 3600)
            u_age = _clip(age_h / cfg.stale_after_h)
            d = 0.0 if o.segment_id == sid else net.metric_distance_to_segment(o.lon, o.lat, sid)
            if d > 0 and exposure(net, o.segment_id) != target_exp:
                d *= EXPOSURE_MISMATCH_FACTOR  # a flat-road sensor says little about a bridge deck or a hill
            u_dist = _clip(d / cfg.sensor_influence_m)
            u_q = 0.3 if o.quality == Quality.suspect else 0.0
            u = 1 - (1 - u_age) * (1 - u_dist) * (1 - u_q)
            if u < best_u:
                best_u, best_src = u, o
        if best_src is None:
            reasons.append("no usable observation in range")
        else:
            age_h = (now - best_src.observed_at).total_seconds() / 3600
            where = "on segment" if best_src.segment_id == sid else "nearby station"
            reasons.append(f"best evidence {best_src.observation_id} ({where}, {age_h:.1f} h old, {best_src.quality.value})")
        fresh_direct = [o for o in direct if (now - o.observed_at).total_seconds() / 3600 <= cfg.stale_after_h]
        conflict = len({o.is_hazard() for o in fresh_direct}) > 1
        if conflict:
            best_u = max(best_u, 0.8)
            reasons.append("conflicting fresh observations")
        hazard_claims = [o for o in fresh_direct if o.is_hazard()]
        unverified_hazard = bool(hazard_claims) and not any(o.source_type == SourceType.rover_synthetic
                                                            for o in fresh_direct)
        if unverified_hazard:
            # a hazard claimed by a station or a notice is not knowledge until the rover verifies it
            best_u = max(best_u, 0.8)
            reasons.append("hazard reported but not yet verified by the rover")
        out[sid] = {"uncertainty": round(best_u, 3), "conflict": conflict, "reasons": reasons,
                    "best_observation_id": best_src.observation_id if best_src else None,
                    "direct_hazard_evidence": any(o.is_hazard() for o in fresh_direct),
                    "unverified_hazard": unverified_hazard}
    return out


# ------------------------------------------------------------------ priority
def rank_candidates(net: RoadNetwork, obs: list[Observation], weather: WeatherSnapshot, now: datetime,
                    cfg: Settings, distances: dict[str, float], exclude: set[str] | None = None) -> list[InspectionCandidate]:
    exclude = exclude or set()
    r_base, r_reasons = weather_risk(weather)
    t_min = weather.air_temp_c if weather.forecast_min_temp_c is None else min(weather.air_temp_c, weather.forecast_min_temp_c)
    # Structure/terrain modifiers only apply when freezing is plausible (near/below 0 C or snowing).
    cold = r_base > 0 and (t_min <= 2.0 or max(weather.snowfall_cm, weather.forecast_snowfall_cm or 0) > 0)
    unc = segment_uncertainty(net, obs, now, cfg)
    reachable = {sid: distances.get(s.waypoint_id) for sid, s in net.segments.items()}
    finite = [d for d in reachable.values() if d is not None]
    dmax = max(finite) if finite else 1.0
    w = cfg.weights
    cands = []
    for sid, seg in net.segments.items():
        reasons = list(r_reasons)
        r = r_base
        if seg.is_bridge and cold:
            r = _clip(r + 0.15)
            reasons.append("bridge deck (freezes earlier)")
        if seg.grade_pct is not None and seg.grade_pct >= STEEP_GRADE_PCT and cold:
            r = _clip(r + 0.10)
            reasons.append(f"steep grade {seg.grade_pct:.1f}%")
        if unc[sid]["direct_hazard_evidence"]:
            r = _clip(r + 0.2)
            reasons.append("recent observation reports hazard")
        u = unc[sid]["uncertainty"]
        reasons += unc[sid]["reasons"]
        i = IMPORTANCE[seg.road_class]
        d_m = reachable[sid]
        dprox = 0.0 if d_m is None else _clip(1 - d_m / max(dmax, 1.0))
        e = 1.0 if unc[sid]["unverified_hazard"] else 0.0   # a rover-verified hazard is known, not awaiting a check
        if e:
            reasons.append("reported hazard awaiting rover verification")
        p = min(1.0, w.risk * r + w.uncertainty * u + w.importance * i + w.proximity * dprox + w.verification * e)
        eligible = (d_m is not None and p >= cfg.eligibility_threshold and r >= cfg.min_risk_for_dispatch
                    and sid not in exclude and sid in net.inspectable)
        if d_m is None:
            reasons.append("unreachable from rover position")
        if sid not in net.inspectable:
            reasons.append("junction stub shorter than inspection minimum")
        if r < cfg.min_risk_for_dispatch:
            reasons.append("weather screening risk below dispatch minimum")
        cands.append(InspectionCandidate(segment_id=sid, waypoint_id=seg.waypoint_id, name=seg.name,
                                         risk=round(r, 3), uncertainty=round(u, 3), importance=i,
                                         proximity=round(dprox, 3), priority=round(p, 3), verification=e,
                                         network_distance_m=None if d_m is None else round(d_m, 1),
                                         reasons=reasons, eligible=eligible))
    cands.sort(key=lambda c: (-c.priority, c.segment_id))
    return cands
