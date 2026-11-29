"""Shared data contracts for every FrostPilot module.

These models are the interface between the geospatial engine, the simulator,
the safety gateway, the agent and the dashboard. Change them deliberately:
every other module depends on them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- enums
class RoadClass(str, Enum):
    arterial = "arterial"
    collector = "collector"
    local = "local"


class SurfaceState(str, Enum):
    dry = "dry"
    wet = "wet"
    slush = "slush"
    snow = "snow"
    ice = "ice"
    unknown = "unknown"


HAZARD_STATES = {SurfaceState.slush, SurfaceState.snow, SurfaceState.ice}


class Quality(str, Enum):
    valid = "valid"        # passed all checks
    suspect = "suspect"    # usable with reduced weight (e.g. stale)
    invalid = "invalid"    # failed hard checks; never used for decisions


class SourceType(str, Enum):
    rwis_synthetic = "rwis_synthetic"      # synthetic fixed road-weather station
    rover_synthetic = "rover_synthetic"    # simulated mobile inspection observation
    external_report = "external_report"    # untrusted text report (notice, email, web)
    live_weather = "live_weather"          # real Open-Meteo data


class MissionState(str, Enum):
    IDLE = "IDLE"
    COLLECTING = "COLLECTING"
    VALIDATING = "VALIDATING"
    ASSESSING = "ASSESSING"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    OBSERVING = "OBSERVING"
    REPLANNING = "REPLANNING"
    UPDATING = "UPDATING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES = {MissionState.COMPLETED, MissionState.FAILED, MissionState.CANCELLED}


class RoverState(str, Enum):
    idle = "idle"
    moving = "moving"
    arrived = "arrived"
    blocked = "blocked"
    arrival_failed = "arrival_failed"
    stopped = "stopped"        # emergency stop / cancellation
    fault = "fault"


# ---------------------------------------------------------------- geo
class RoadSegment(BaseModel):
    segment_id: str
    name: str
    road_class: RoadClass
    is_bridge: bool = False
    oneway: bool = False
    grade_pct: float | None = None   # |elevation change| / length, from DEM endpoints
    length_m: float
    from_node: str
    to_node: str
    waypoint_id: str                       # inspection waypoint (segment midpoint)
    coords: list[tuple[float, float]]      # [(lon, lat), ...] WGS84
    source: str                            # dataset name
    is_synthetic: bool


class WeatherSnapshot(BaseModel):
    source: str
    is_synthetic: bool
    fetched_at: datetime
    valid_time: datetime
    air_temp_c: float
    precipitation_mm: float
    snowfall_cm: float
    weather_code: int | None = None
    wind_speed_kmh: float | None = None
    forecast_min_temp_c: float | None = None
    forecast_snowfall_cm: float | None = None


class Observation(BaseModel):
    observation_id: str
    segment_id: str | None = None
    lon: float
    lat: float
    observed_at: datetime | None
    source_type: SourceType
    source_id: str
    surface_state: SurfaceState = SurfaceState.unknown
    surface_temp_c: float | None = None
    friction: float | None = None          # 0..1, lower is more slippery
    quality: Quality = Quality.valid
    quality_flags: list[str] = Field(default_factory=list)
    is_synthetic: bool = True
    provenance: str = ""
    mission_id: str | None = None

    def is_hazard(self) -> bool:
        if self.surface_state in HAZARD_STATES:
            return True
        return self.friction is not None and self.friction < 0.4


class InspectionCandidate(BaseModel):
    segment_id: str
    waypoint_id: str
    name: str
    risk: float          # R: weather screening risk (reason to inspect, NOT a confirmed hazard)
    uncertainty: float   # U: heuristic monitoring uncertainty
    importance: float    # I: road importance
    proximity: float     # D: distance efficiency from rover
    priority: float      # P = min(1, wR*R + wU*U + wI*I + wD*D + wE*E)
    verification: float = 0.0   # E: 1 if a fresh hazard report awaits rover verification
    network_distance_m: float | None
    reasons: list[str]
    eligible: bool       # priority >= configured threshold and reachable


class Route(BaseModel):
    route_id: str
    targets: list[str]                 # ordered inspection waypoint ids
    node_path: list[str]               # full node sequence incl. start and return to depot
    legs: list[list[str]]              # node path per leg (start->t1, t1->t2, ..., tn->depot)
    total_distance_m: float
    est_time_s: float
    avoided_edges: list[str]
    feasible: bool
    reason: str = ""


# ---------------------------------------------------------------- execution
class SimulatorStatus(BaseModel):
    state: RoverState
    node_id: str | None                # node the rover is at (None while mid-edge)
    lon: float
    lat: float
    target_waypoint: str | None = None
    blocked_edge: str | None = None
    distance_travelled_m: float = 0.0
    sim_time_s: float = 0.0
    last_event: str = ""
    path_taken: list[str] = Field(default_factory=list)


class ToolError(BaseModel):
    code: str          # e.g. policy_denied, invalid_arguments, timeout, not_found, precondition_failed
    message: str


class ToolRequest(BaseModel):
    call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    call_id: str
    name: str
    ok: bool
    data: dict[str, Any] | None = None
    error: ToolError | None = None
    denied: bool = False
    duration_ms: float = 0.0


class WorkOrder(BaseModel):
    work_order_id: str
    mission_id: str
    segment_id: str
    observation_id: str
    priority: Literal["low", "medium", "high"]
    reason: str
    status: Literal["sandbox_open"] = "sandbox_open"
    created_at: datetime
    idempotency_key: str


class Mission(BaseModel):
    mission_id: str
    run_id: str
    trigger: str
    mode: str                 # e.g. "llm:adaption/glm-5.3-flash" or "deterministic"
    scenario: str
    state: MissionState = MissionState.IDLE
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None
    outcome: str | None = None
    summary: str | None = None


class AuditEvent(BaseModel):
    run_id: str
    mission_id: str | None
    ts: datetime = Field(default_factory=utcnow)
    seq: int = 0
    state: str | None = None
    kind: str                         # tool_call, tool_result, decision, policy_denial, state_change, error, cancel, llm_call
    tool: str | None = None
    arguments: dict[str, Any] | None = None
    result_summary: str | None = None
    explanation: str | None = None
    error: str | None = None
    retry: int = 0
    cost_credits: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    duration_ms: float | None = None
    cancelled: bool = False
    provenance: str | None = None
