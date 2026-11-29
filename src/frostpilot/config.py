"""Central configuration. Values come from environment (.env) with safe defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(REPO_ROOT / ".env")


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


@dataclass(frozen=True)
class PriorityWeights:
    risk: float = 0.40
    uncertainty: float = 0.35
    importance: float = 0.15
    proximity: float = 0.10
    # E: a fresh, not yet rover-verified hazard report on the segment (station or notice). Verifying reported
    # hazards comes first: without this term a reported icy bridge ranked below hundreds of unobserved roads.
    verification: float = 0.15


@dataclass(frozen=True)
class Settings:
    # LLM
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "deterministic"))
    adaption_model: str = field(default_factory=lambda: os.getenv("ADAPTION_MODEL", "glm-5.3-flash"))
    llm_timeout_s: float = field(default_factory=lambda: _f("LLM_TIMEOUT_S", 45))

    # Data / simulator
    weather_source: str = field(default_factory=lambda: os.getenv("WEATHER_SOURCE", "scenario"))
    simulator: str = field(default_factory=lambda: os.getenv("SIMULATOR", "local"))
    sim_time_scale: float = field(default_factory=lambda: _f("SIM_TIME_SCALE", 20))
    rover_speed_mps: float = 6.0
    network_path: Path = REPO_ROOT / "data" / "networks" / "edmonton_river_valley.geojson"
    # Rover depot: nearest intersection to this point (Whyte Ave / 106 St area, Old Strathcona)
    depot_lonlat: tuple[float, float] = (-113.5035, 53.5181)
    scenario_dir: Path = REPO_ROOT / "data" / "scenarios"

    # Storage / traces
    db_path: Path = field(default_factory=lambda: REPO_ROOT / os.getenv("FROSTPILOT_DB", "runtime/frostpilot.db"))
    trace_dir: Path = field(default_factory=lambda: REPO_ROOT / os.getenv("FROSTPILOT_TRACE_DIR", "traces"))

    # Edmonton (Open-Meteo point for the case-study area)
    weather_lat: float = 53.5240
    weather_lon: float = -113.5050

    # Scoring
    weights: PriorityWeights = PriorityWeights()
    eligibility_threshold: float = 0.45   # minimum P for a segment to be eligible for dispatch
    min_risk_for_dispatch: float = 0.2    # monitoring gaps only justify dispatch when weather makes hazards plausible
    stale_after_h: float = 6.0            # observation age considered fully stale
    sensor_influence_m: float = 1200.0    # distance at which a station gives no information
    match_tolerance_m: float = 60.0       # observation-to-road snapping tolerance

    # Mission limits (code-enforced by the gateway)
    max_targets: int = 3
    max_route_distance_m: float = 9000.0
    max_tool_calls: int = 60
    max_llm_calls: int = 45
    max_mission_seconds: float = 600.0
    max_cost_credits: float = 0.05        # Adaption credits per mission
    max_consecutive_invalid: int = 3
    rover_wait_max_s: float = 30.0


def get_settings() -> Settings:
    return Settings()
