"""Geo engine tests on the REAL OpenStreetMap network (Edmonton river valley)."""
from datetime import timedelta

import networkx as nx

from frostpilot.geo.network import edge_key
from frostpilot.geo.routing import network_distances, plan_route, shortest_path
from frostpilot.geo.scoring import rank_candidates, segment_uncertainty, validate_observations, weather_risk
from frostpilot.geo.landmarks import default_landmarks
from frostpilot.schemas import Observation, Quality, SourceType, SurfaceState, utcnow

L = default_landmarks()   # real places resolved by location + street name
HLB, WALTERDALE, DUGGAN, WALTERDALE_HILL = L["HIGH_LEVEL_BRIDGE"], L["WALTERDALE_BRIDGE"], L["DUGGAN_BRIDGE"], L["WALTERDALE_HILL"]


def test_real_network_loaded(net):
    assert not net.is_synthetic and net.source == "OpenStreetMap"
    assert 500 < len(net.segments) < 600   # every drivable public road in the study box
    assert "OpenStreetMap" in net.metadata["attribution"]
    assert net.segments[HLB].is_bridge and net.segments[HLB].name == "109 Street NW"


def test_topology_from_osm_node_ids(net):
    # every segment's endpoints are OSM node ids, shared exactly between connecting segments
    for s in net.segments.values():
        assert s.from_node.startswith("N") and s.from_node[1:].isdigit()
    # High Level Bridge deck continues into 109 St south of the river at the same OSM node
    assert net.segments[HLB].to_node == net.segments[L["HLB_SOUTH_ABUTMENT"]].from_node


def test_strongly_connected_and_depot(net):
    assert nx.is_strongly_connected(net.graph)
    lon, lat = net.node_lonlat(net.depot_node)
    assert abs(lat - 53.5181) < 0.001 and abs(lon + 113.5035) < 0.001
    names = {net.segments[d["segment_id"]].name for _, _, d in net.graph.out_edges(net.depot_node, data=True)}
    assert names <= {"Whyte Avenue NW", "106 Street NW"}


def test_one_way_rules_respected(net):
    hlb = net.segments[HLB]          # High Level Bridge carries southbound traffic only
    assert hlb.oneway
    assert net.graph.has_edge(hlb.from_node, hlb.waypoint_id)
    assert not net.graph.has_edge(hlb.waypoint_id, hlb.from_node)
    lat_from = net.node_lonlat(hlb.from_node)[1]
    lat_to = net.node_lonlat(hlb.to_node)[1]
    assert lat_from > lat_to         # legal direction is north -> south
    wd = net.segments[WALTERDALE]    # Walterdale Bridge carries northbound traffic only
    assert net.node_lonlat(wd.from_node)[1] < net.node_lonlat(wd.to_node)[1]
    two_way = net.segments[L["RIVER_VALLEY_RD"]]  # River Valley Road (two-way)
    assert net.graph.has_edge(two_way.to_node, two_way.waypoint_id)


def test_lengths_are_metric_and_geometry_is_curved(net):
    total = sum(s.length_m for s in net.segments.values())
    assert 60000 < total < 70000
    hlb = net.segments[HLB]
    assert 700 < hlb.length_m < 780          # High Level Bridge deck ~ 0.75 km
    geom = net.edge_geom(hlb.from_node, hlb.waypoint_id)
    assert len(geom) >= 2
    half = sum(((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5 for (x1, y1), (x2, y2) in zip(geom, geom[1:]))
    assert abs(half - hlb.length_m / 2) < 0.5


def test_grade_from_dem(net):
    assert net.segments[WALTERDALE_HILL].grade_pct and net.segments[WALTERDALE_HILL].grade_pct > 4
    assert net.segments[HLB].grade_pct is None   # bridges: DEM cannot resolve deck grade


def test_routing_obeys_one_way(net):
    hlb = net.segments[HLB]
    path, _ = shortest_path(net, net.depot_node, hlb.waypoint_id)
    assert path[-2] == hlb.from_node             # bridge is entered from its north end
    for a, b in zip(path, path[1:]):
        assert net.graph.has_edge(a, b)


def test_blocked_replan_and_no_alternative(net):
    a, b = net.depot_node, net.segments[DUGGAN].waypoint_id
    path, dist = shortest_path(net, a, b)
    blocked = {edge_key(path[2], path[3])}
    p2, d2 = shortest_path(net, a, b, blocked)
    assert edge_key(path[2], path[3]) not in {edge_key(x, y) for x, y in zip(p2, p2[1:])} and d2 > dist
    seg = net.segments[DUGGAN]
    closed = {edge_key(seg.from_node, seg.waypoint_id), edge_key(seg.waypoint_id, seg.to_node)}
    assert shortest_path(net, a, b, closed) is None


def test_plan_route_round_trip_and_budget(net):
    r = plan_route(net, net.depot_node, ["WP-" + DUGGAN, "WP-" + L["SASK_DR_EAST"]], max_distance_m=9000)
    assert r.feasible and r.node_path[0] == net.depot_node and r.node_path[-1] == net.depot_node
    assert len(r.legs) == 3
    assert not plan_route(net, net.depot_node, ["WP-" + HLB], max_distance_m=1000).feasible


def test_validation_flags(net, cfg, scenario):
    pub, _ = scenario("data_quality")
    v = {o.source_id: o for o in validate_observations(pub.station_observations, net, utcnow(), cfg)}
    assert v["RWIS-WHYTE"].quality == Quality.suspect
    assert "friction_out_of_range" in v["RWIS-GATEWAY"].quality_flags and v["RWIS-GATEWAY"].quality == Quality.invalid
    assert "future_timestamp" in v["RWIS-RVR"].quality_flags
    assert "outside_network_area" in v["RWIS-FAR"].quality_flags
    assert "missing_timestamp" in v["RWIS-NOCLOCK"].quality_flags
    assert v["RWIS-HLB-A"].segment_id == HLB      # snapped to the real bridge geometry


def test_conflict_raises_uncertainty(net, cfg, scenario):
    pub, _ = scenario("data_quality")
    now = utcnow()
    u = segment_uncertainty(net, validate_observations(pub.station_observations, net, now, cfg), now, cfg)
    assert u[HLB]["conflict"] and u[HLB]["uncertainty"] >= 0.8


def test_low_risk_has_no_eligible_candidates(net, cfg, scenario):
    pub, _ = scenario("low_risk")
    now = utcnow()
    r, _ = weather_risk(pub.weather)
    assert r < cfg.min_risk_for_dispatch
    c = rank_candidates(net, validate_observations(pub.station_observations, net, now, cfg), pub.weather, now, cfg,
                        network_distances(net, net.depot_node))
    assert not any(x.eligible for x in c)


def test_freezing_prioritises_bridges_and_grades(net, cfg, scenario):
    pub, _ = scenario("freezing_normal")
    now = utcnow()
    c = rank_candidates(net, validate_observations(pub.station_observations, net, now, cfg), pub.weather, now, cfg,
                        network_distances(net, net.depot_node))
    top5 = [x for x in c if x.eligible][:5]
    assert all(net.segments[x.segment_id].is_bridge or (net.segments[x.segment_id].grade_pct or 0) >= 4 for x in top5)
    assert all(0 <= x.priority <= 1 for x in c)
    stubs = [x for x in c if x.segment_id not in net.inspectable]
    assert stubs and not any(x.eligible for x in stubs)


def test_exposure_mismatch_and_fresh_observation(net, cfg, scenario):
    pub, _ = scenario("freezing_normal")
    now = utcnow()
    before = segment_uncertainty(net, validate_observations(pub.station_observations, net, now, cfg), now, cfg)
    lon, lat = net.node_lonlat("WP-" + HLB)
    rov = Observation(observation_id="OBS-ROV-T", segment_id=HLB, lon=lon, lat=lat,
                      observed_at=now - timedelta(minutes=1), source_type=SourceType.rover_synthetic,
                      source_id="rover", surface_state=SurfaceState.ice, friction=0.2)
    after = segment_uncertainty(net, validate_observations(pub.station_observations + [rov], net, now, cfg), now, cfg)
    assert after[HLB]["uncertainty"] < 0.05 < before[HLB]["uncertainty"]


def test_unverified_hazard_report_is_verified_first(net, cfg, scenario):
    """A fresh hazard claim (station or notice) keeps uncertainty high and earns the verification term E,
    so it outranks hundreds of merely unobserved roads; once the rover has looked, E no longer applies."""
    pub, _ = scenario("data_quality")          # contains a fresh 'ice' station reading on the High Level Bridge
    now = utcnow()
    obs = validate_observations(pub.station_observations, net, now, cfg)
    u = segment_uncertainty(net, obs, now, cfg)
    assert u[HLB]["uncertainty"] >= 0.8 and u[HLB]["direct_hazard_evidence"]
    c = rank_candidates(net, obs, pub.weather, now, cfg, network_distances(net, net.depot_node))
    assert c[0].segment_id == HLB and "reported hazard awaiting rover verification" in c[0].reasons
    lon, lat = net.node_lonlat("WP-" + HLB)
    rov = Observation(observation_id="OBS-ROV-V", segment_id=HLB, lon=lon, lat=lat, observed_at=now,
                      source_type=SourceType.rover_synthetic, source_id="rover", surface_state=SurfaceState.ice)
    u2 = segment_uncertainty(net, validate_observations(pub.station_observations + [rov], net, now, cfg), now, cfg)
    assert "hazard reported but not yet verified by the rover" not in u2[HLB]["reasons"]
