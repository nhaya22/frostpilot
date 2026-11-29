"""Local mobile-rover simulator.

Real computational state: the rover advances along graph edges at a configured
speed in a background thread (sim time = wall time x time_scale). Obstacles are
only discovered when the rover tries to enter a blocked edge; it then stops at
the last node and reports `blocked`. Observations are available only after a
verified arrival at an inspection waypoint and are drawn from the hidden
scenario conditions with bounded sensor noise (seeded).
"""
from __future__ import annotations

import random
import threading
import time

from shapely.geometry import LineString

from frostpilot.geo.network import RoadNetwork, edge_key, to_lonlat
from frostpilot.schemas import Observation, RoverState, SimulatorStatus, SourceType, SurfaceState, utcnow
from frostpilot.sim.base import SimulatorAdapter
from frostpilot.sim.scenario import HiddenScenario, new_id

TICK_S = 0.05
SETTLED = {RoverState.idle, RoverState.arrived, RoverState.blocked, RoverState.arrival_failed,
           RoverState.stopped, RoverState.fault}


class LocalSimulator(SimulatorAdapter):
    name = "local"
    is_remote = False

    def __init__(self, net: RoadNetwork, hidden: HiddenScenario, *, speed_mps: float = 6.0,
                 time_scale: float = 20.0, start_node: str | None = None, seed: int = 7, tick_s: float = TICK_S):
        self.net = net
        self._hidden = hidden
        self.speed = speed_mps
        self.time_scale = time_scale
        self.tick_s = tick_s
        self._rng = random.Random(seed)
        self._lock = threading.RLock()
        self._settled = threading.Event()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._arrival_fail_left = dict(hidden.arrival_failures)
        # Closure turnarounds: after hitting a closure the rover may reverse back along the edge it
        # arrived on (a signed-closure U-turn). Kept here so the simulator and the router agree.
        self.turnarounds: dict[tuple[str, str], dict] = {}
        start = start_node or net.depot_node
        lon, lat = net.node_lonlat(start)
        self._st = SimulatorStatus(state=RoverState.idle, node_id=start, lon=lon, lat=lat, path_taken=[start])
        self._settled.set()

    # ------------------------------------------------------------------ interface
    def initialize(self) -> SimulatorStatus:
        return self.get_status()

    def get_status(self) -> SimulatorStatus:
        with self._lock:
            return self._st.model_copy(deep=True)

    def move_along(self, node_path: list[str], target_waypoint: str) -> SimulatorStatus:
        with self._lock:
            if self._st.state == RoverState.moving:
                raise RuntimeError("rover is already moving")
            if self._st.state == RoverState.stopped:
                raise RuntimeError("rover is emergency-stopped; human reset required")
            if not node_path or node_path[0] != self._st.node_id:
                raise ValueError(f"path must start at rover node {self._st.node_id}")
            if node_path[-1] != target_waypoint:
                raise ValueError("path must end at the target waypoint")
            for a, b in zip(node_path, node_path[1:]):
                if not self.net.graph.has_edge(a, b) and (a, b) not in self.turnarounds:
                    raise ValueError(f"path uses non-existent or illegal edge {a}->{b}")
            self._st.state = RoverState.moving
            self._st.target_waypoint = target_waypoint
            self._st.blocked_edge = None
            self._st.last_event = f"departed {node_path[0]} toward {target_waypoint}"
            self._settled.clear()
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._run, args=(list(node_path),), daemon=True)
            self._thread.start()
            return self._st.model_copy(deep=True)

    def wait(self, timeout_s: float) -> SimulatorStatus:
        self._settled.wait(timeout=max(0.0, timeout_s))
        return self.get_status()

    def get_observation(self, mission_id: str) -> Observation:
        with self._lock:
            st = self._st
            if st.state != RoverState.arrived or st.node_id is None:
                raise RuntimeError(f"no verified arrival (rover state: {st.state.value})")
            seg = self.net.segment_for_waypoint(st.node_id)
            if seg is None:
                raise RuntimeError("rover is not at an inspection waypoint")
            truth = self._hidden.conditions.get(seg.segment_id, self._hidden.default_condition)
            temp = truth.get("surface_temp_c")
            fric = truth.get("friction")
            return Observation(
                observation_id=new_id("OBS-ROV"), segment_id=seg.segment_id, lon=st.lon, lat=st.lat,
                observed_at=utcnow(), source_type=SourceType.rover_synthetic, source_id="rover-1(local-sim)",
                surface_state=SurfaceState(truth.get("surface_state", "unknown")),
                surface_temp_c=None if temp is None else round(temp + self._rng.uniform(-0.3, 0.3), 2),
                friction=None if fric is None else round(min(1, max(0, fric + self._rng.uniform(-0.03, 0.03))), 3),
                is_synthetic=True, mission_id=mission_id,
                provenance=f"SIMULATED rover reading at {st.node_id} after verified arrival (local simulator)")

    def stop(self) -> tuple[bool, str]:
        self._stop_evt.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        with self._lock:
            if t is not None and t.is_alive():
                self._st.state = RoverState.fault
                return False, "movement thread did not acknowledge stop within 2s"
            self._st.state = RoverState.stopped
            self._st.last_event = "emergency stop acknowledged"
            self._settled.set()
            return True, "local simulator movement halted and acknowledged"

    def reset_after_stop(self) -> SimulatorStatus:
        """Human-initiated recovery: snap to the last visited node and return to idle."""
        with self._lock:
            last = self._st.path_taken[-1]
            lon, lat = self.net.node_lonlat(last)
            self._st.state, self._st.node_id, self._st.lon, self._st.lat = RoverState.idle, last, lon, lat
            self._st.last_event = "operator reset after stop"
            self._settled.set()
            return self._st.model_copy(deep=True)

    def close(self) -> None:
        self._stop_evt.set()

    # ------------------------------------------------------------------ movement
    def _run(self, path: list[str]) -> None:
        try:
            for a, b in zip(path, path[1:]):
                if self._stop_evt.is_set():
                    return
                ek = edge_key(a, b)
                if ek in self._hidden.blocked_edges:
                    with self._lock:
                        # allow reversing back along the arrival segment as far as the previous intersection
                        taken = self._st.path_taken
                        for i in range(len(taken) - 1, 0, -1):
                            u, v = taken[i], taken[i - 1]
                            if not self.net.graph.has_edge(u, v) and self.net.graph.has_edge(v, u):
                                back = self.net.graph.edges[v, u]
                                self.turnarounds[(u, v)] = {"length_m": back["length_m"], "segment_id": back["segment_id"],
                                                            "geom": list(back["geom"])[::-1], "turnaround": True}
                            if self.net.graph.nodes[v]["kind"] == "intersection":
                                break
                        self._st.state = RoverState.blocked
                        self._st.blocked_edge = ek
                        self._st.last_event = f"obstacle detected on edge {ek}; holding at {a}"
                        self._settled.set()
                    return
                edata = self.net.graph.edges[a, b] if self.net.graph.has_edge(a, b) else self.turnarounds[(a, b)]
                length = edata["length_m"]
                line = LineString(edata["geom"])  # true road geometry
                with self._lock:
                    self._st.node_id = None
                done = 0.0
                while done < length:
                    if self._stop_evt.is_set():
                        return  # stop() sets the final state
                    time.sleep(self.tick_s)
                    inc = min(self.speed * self.tick_s * self.time_scale, length - done)
                    done += inc
                    pt = line.interpolate(done / length, normalized=True)
                    lon, lat = to_lonlat(pt.x, pt.y)
                    with self._lock:
                        self._st.lon, self._st.lat = lon, lat
                        self._st.distance_travelled_m += inc
                        self._st.sim_time_s += self.tick_s * self.time_scale
                with self._lock:
                    self._st.node_id = b
                    self._st.lon, self._st.lat = self.net.node_lonlat(b)
                    self._st.path_taken.append(b)
            target = path[-1]
            with self._lock:
                left = self._arrival_fail_left.get(target, 0)
                if left > 0:
                    self._arrival_fail_left[target] = left - 1
                    self._st.state = RoverState.arrival_failed
                    self._st.last_event = f"arrival at {target} not confirmed (localisation check failed)"
                else:
                    self._st.state = RoverState.arrived
                    self._st.last_event = f"arrival at {target} confirmed"
                self._settled.set()
        except Exception as e:  # never leave the rover in 'moving' silently
            with self._lock:
                self._st.state = RoverState.fault
                self._st.last_event = f"simulator fault: {e}"
                self._settled.set()
