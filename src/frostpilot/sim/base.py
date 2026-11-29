"""Simulator adapter interface shared by the local simulator and any Cyberwave adapter."""
from __future__ import annotations

from abc import ABC, abstractmethod

from frostpilot.schemas import Observation, SimulatorStatus


class SimulatorAdapter(ABC):
    name: str = "abstract"
    is_remote: bool = False

    @abstractmethod
    def initialize(self) -> SimulatorStatus: ...

    @abstractmethod
    def get_status(self) -> SimulatorStatus: ...

    @abstractmethod
    def move_along(self, node_path: list[str], target_waypoint: str) -> SimulatorStatus:
        """Start (non-blocking) movement along a precomputed node path ending at target_waypoint."""

    @abstractmethod
    def wait(self, timeout_s: float) -> SimulatorStatus:
        """Block until movement settles (arrived/blocked/failed/stopped) or timeout."""

    @abstractmethod
    def get_observation(self, mission_id: str) -> Observation:
        """Sensor reading at the current waypoint. Raises if the rover has not verifiably arrived."""

    @abstractmethod
    def stop(self) -> tuple[bool, str]:
        """Emergency stop. Returns (confirmed, detail). Must not claim confirmation it cannot verify."""

    @abstractmethod
    def close(self) -> None: ...
