"""Per-mission working memory shared by tool handlers (never exposed raw to the LLM)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from frostpilot.config import Settings
from frostpilot.geo.network import RoadNetwork
from frostpilot.safety.audit import Auditor
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.schemas import InspectionCandidate, MissionState, Observation, Route, WeatherSnapshot, WorkOrder
from frostpilot.sim.base import SimulatorAdapter
from frostpilot.sim.scenario import PublicScenario
from frostpilot.storage.db import Database


class PolicyDenied(Exception):
    """A code-enforced rule rejected the call. Logged as a policy violation."""

    def __init__(self, rule: str, detail: str):
        super().__init__(detail)
        self.rule, self.detail = rule, detail


class ToolFailure(Exception):
    """The tool ran but could not complete (timeout, unavailable, no path...)."""

    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code, self.message, self.retryable = code, message, retryable


@dataclass
class MissionContext:
    cfg: Settings
    net: RoadNetwork
    db: Database
    sim: SimulatorAdapter
    pub: PublicScenario
    audit: Auditor
    killswitch: KillSwitch
    mission_id: str
    started_at: datetime
    weather_source: str = "scenario"
    started_monotonic: float = 0.0

    state: MissionState = MissionState.IDLE
    tool_calls: int = 0
    weather: WeatherSnapshot | None = None
    weather_attempts: int = 0
    observations: list[Observation] = field(default_factory=list)   # validated: stations + reports + rover
    observations_loaded: bool = False
    candidates: list[InspectionCandidate] = field(default_factory=list)
    route: Route | None = None
    blocked_edges: set[str] = field(default_factory=set)
    inspected: set[str] = field(default_factory=set)                 # waypoint ids observed this mission
    abandoned: set[str] = field(default_factory=set)                 # waypoints dropped after replanning
    mission_obs: dict[str, Observation] = field(default_factory=dict)
    applied_obs: set[str] = field(default_factory=set)               # observation ids written to segment state
    work_orders: dict[str, WorkOrder] = field(default_factory=dict)
    verified_work_orders: set[str] = field(default_factory=set)
    reports: dict[str, dict] = field(default_factory=dict)           # report_id -> extraction result
    last_read_arrival: str | None = None                             # guards duplicate reads of one arrival
    finished: bool = False
    finish_outcome: str | None = None
    finish_summary: str | None = None
    consecutive_failures: dict[str, int] = field(default_factory=dict)
