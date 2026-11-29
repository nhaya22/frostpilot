"""Scenario loading. A scenario is split into a PUBLIC part (what the agent's tools
may see: weather, station records, external reports) and a HIDDEN part (true road
surface conditions, obstacles, failure injections) that only the simulator holds.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from frostpilot.geo.network import RoadNetwork, edge_key
from frostpilot.schemas import Observation, SourceType, SurfaceState, WeatherSnapshot, utcnow


@dataclass
class PublicScenario:
    name: str
    description: str
    weather: WeatherSnapshot
    weather_failures: int                      # number of simulated API timeouts before success
    station_observations: list[Observation]
    external_reports: list[dict]               # {report_id, source, received_at, text}


@dataclass
class HiddenScenario:
    conditions: dict[str, dict]                # segment_id -> {surface_state, surface_temp_c, friction}
    blocked_edges: set[str]
    arrival_failures: dict[str, int]           # waypoint -> number of failed arrivals
    default_condition: dict = field(default_factory=lambda: {"surface_state": "dry", "surface_temp_c": 2.0, "friction": 0.8})


def load_scenario(path: Path, net: RoadNetwork, now: datetime | None = None) -> tuple[PublicScenario, HiddenScenario]:
    now = now or utcnow()
    raw = json.loads(Path(path).read_text())
    w = raw["weather"]
    weather = WeatherSnapshot(source=f"scenario:{raw['name']} (synthetic)", is_synthetic=True, fetched_at=now,
                              valid_time=now, air_temp_c=w["air_temp_c"], precipitation_mm=w.get("precipitation_mm", 0),
                              snowfall_cm=w.get("snowfall_cm", 0), weather_code=w.get("weather_code"),
                              wind_speed_kmh=w.get("wind_speed_kmh"),
                              forecast_min_temp_c=w.get("forecast_min_temp_c"),
                              forecast_snowfall_cm=w.get("forecast_snowfall_cm"))
    stations = []
    for i, s in enumerate(raw.get("stations", [])):
        if "segment_id" in s and s["segment_id"] in net.segments and "lon" not in s:
            lon, lat = net.node_lonlat(net.segments[s["segment_id"]].waypoint_id)
        else:
            lon, lat = s["lon"], s["lat"]
        observed = None if s.get("age_h") is None else now - timedelta(hours=s["age_h"])
        stations.append(Observation(
            observation_id=s.get("observation_id", f"OBS-RWIS-{i + 1:03d}"),
            segment_id=s.get("declared_segment_id"),
            lon=lon, lat=lat, observed_at=observed, source_type=SourceType.rwis_synthetic,
            source_id=s.get("source_id", f"RWIS-{i + 1}"),
            surface_state=SurfaceState(s.get("surface_state", "unknown")),
            surface_temp_c=s.get("surface_temp_c"), friction=s.get("friction"),
            is_synthetic=True, provenance=f"synthetic RWIS record from scenario '{raw['name']}'"))
    reports = []
    for r in raw.get("external_reports", []):
        reports.append({"report_id": r["report_id"], "source": r.get("source", "unknown"),
                        "received_at": (now - timedelta(hours=r.get("age_h", 0.5))).isoformat(),
                        "text": r["text"]})
    pub = PublicScenario(name=raw["name"], description=raw.get("description", ""), weather=weather,
                         weather_failures=int(raw.get("weather_failures", 0)),
                         station_observations=stations, external_reports=reports)

    blocked: set[str] = set()
    for ob in raw.get("obstacles", []):
        seg = net.segments[ob["segment_id"]]
        side = ob.get("side", "both")
        if side in ("from", "both"):
            blocked.add(edge_key(seg.from_node, seg.waypoint_id))
        if side in ("to", "both"):
            blocked.add(edge_key(seg.waypoint_id, seg.to_node))
    hidden = HiddenScenario(conditions=raw.get("hidden_conditions", {}), blocked_edges=blocked,
                            arrival_failures=dict(raw.get("arrival_failures", {})))
    if raw.get("default_condition"):
        hidden.default_condition = raw["default_condition"]
    return pub, hidden


def scenario_path(scenario_dir: Path, name: str) -> Path:
    p = scenario_dir / f"{name}.json"
    if not p.exists():
        raise FileNotFoundError(f"scenario '{name}' not found in {scenario_dir}")
    return p


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"
