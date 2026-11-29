import time

import pytest

from frostpilot.geo.routing import shortest_path
from frostpilot.schemas import RoverState, SourceType
from frostpilot.sim.local import LocalSimulator

from frostpilot.geo.landmarks import default_landmarks

L = default_landmarks()
DUGGAN_WP = "WP-" + L["DUGGAN_BRIDGE"]
HLB = L["HIGH_LEVEL_BRIDGE"]


def make(net, hidden, scale=400.0):
    return LocalSimulator(net, hidden, speed_mps=6.0, time_scale=scale)


def test_move_arrive_observe(net, scenario):
    _, hidden = scenario("freezing_normal")
    sim = make(net, hidden)
    with pytest.raises(RuntimeError):
        sim.get_observation("M1")
    path, dist = shortest_path(net, net.depot_node, DUGGAN_WP)
    sim.move_along(path, DUGGAN_WP)
    st = sim.wait(15)
    assert st.state == RoverState.arrived and st.node_id == DUGGAN_WP
    assert abs(st.distance_travelled_m - dist) < 1.0
    lon, lat = net.node_lonlat(DUGGAN_WP)
    assert abs(st.lon - lon) < 1e-6 and abs(st.lat - lat) < 1e-6
    obs = sim.get_observation("M1")
    assert obs.segment_id == L["DUGGAN_BRIDGE"] and obs.surface_state.value == "ice"
    assert obs.source_type == SourceType.rover_synthetic and obs.is_synthetic


def test_rover_follows_road_geometry(net, scenario):
    """Mid-edge positions lie on the real road line, not on a straight chord."""
    from shapely.geometry import Point
    from frostpilot.geo.network import to_metric
    _, hidden = scenario("freezing_normal")
    sim = make(net, hidden, scale=40.0)
    path, _ = shortest_path(net, net.depot_node, DUGGAN_WP)
    sim.move_along(path, DUGGAN_WP)
    worst = 0.0
    for _ in range(25):
        time.sleep(0.05)
        st = sim.get_status()
        p = Point(*to_metric(st.lon, st.lat))
        worst = max(worst, min(line.distance(p) for line in net.metric_lines.values()))
    sim.stop()
    assert worst < 0.5


def test_obstacle_discovered_en_route(net, scenario):
    _, hidden = scenario("blocked_no_alternative")
    sim = make(net, hidden)
    path, _ = shortest_path(net, net.depot_node, DUGGAN_WP)
    sim.move_along(path, DUGGAN_WP)
    st = sim.wait(15)
    assert st.state == RoverState.blocked and st.blocked_edge
    assert st.node_id is not None and st.node_id != DUGGAN_WP
    with pytest.raises(RuntimeError):
        sim.get_observation("M1")


def test_closure_turnaround_on_one_way(net, scenario):
    """Blocked at the closed Duggan Bridge on one-way Sask Dr: the rover may reverse to the previous
    intersection (signed-closure turnaround) and must then be able to get home."""
    from frostpilot.geo.routing import shortest_path as sp_
    _, hidden = scenario("blocked_no_alternative")
    sim = make(net, hidden)
    path, _ = sp_(net, net.depot_node, DUGGAN_WP)
    sim.move_along(path, DUGGAN_WP)
    st = sim.wait(15)
    assert st.state == RoverState.blocked
    assert sp_(net, st.node_id, net.depot_node, hidden.blocked_edges) is None      # trapped by one-way rules
    home = sp_(net, st.node_id, net.depot_node, hidden.blocked_edges, sim.turnarounds)
    assert home is not None
    assert all(net.graph.nodes[a]["kind"] != "intersection" or a == st.node_id for a, _b in sim.turnarounds)
    sim.move_along(home[0], net.depot_node) if home[0][-1] == net.depot_node else None
    assert sim.wait(15).node_id == net.depot_node


def test_arrival_failure_then_retry(net, scenario):
    _, hidden = scenario("arrival_failure")
    sim = make(net, hidden)
    path, _ = shortest_path(net, net.depot_node, DUGGAN_WP)
    sim.move_along(path, DUGGAN_WP)
    assert sim.wait(15).state == RoverState.arrival_failed
    sim.move_along([DUGGAN_WP], DUGGAN_WP)
    assert sim.wait(5).state == RoverState.arrived


def test_invalid_and_wrong_way_paths_rejected(net, scenario):
    _, hidden = scenario("freezing_normal")
    sim = make(net, hidden)
    with pytest.raises(ValueError):
        sim.move_along([net.depot_node, DUGGAN_WP], DUGGAN_WP)   # not adjacent
    hlb = net.segments[HLB]
    sim2 = LocalSimulator(net, hidden, start_node=hlb.to_node)
    with pytest.raises(ValueError):                             # northbound on a southbound-only bridge
        sim2.move_along([hlb.to_node, hlb.waypoint_id], hlb.waypoint_id)


def test_stop_during_movement_is_fast(net, scenario):
    _, hidden = scenario("freezing_normal")
    sim = make(net, hidden, scale=2.0)
    path, _ = shortest_path(net, net.depot_node, "WP-" + HLB)
    sim.move_along(path, "WP-" + HLB)
    time.sleep(0.3)
    t0 = time.perf_counter()
    ok, _ = sim.stop()
    latency = time.perf_counter() - t0
    st = sim.get_status()
    assert ok and st.state == RoverState.stopped and latency < 0.5
    pos = (st.lon, st.lat)
    time.sleep(0.3)
    assert (sim.get_status().lon, sim.get_status().lat) == pos
    with pytest.raises(RuntimeError):
        sim.move_along([st.path_taken[-1]], "x")
