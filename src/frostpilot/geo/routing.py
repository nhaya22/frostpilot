"""Deterministic graph routing (NetworkX Dijkstra) with blocked-edge avoidance.

Route CHOICE minimises a road-class weighted cost (arterials preferred, residential streets only when
needed, see network.ROUTE_FACTOR); every distance returned is the true length in metres of the chosen path.

Multi-target ordering is exact (brute-force permutations) because missions are
capped at a handful of targets; the route always returns to the depot.
"""
from __future__ import annotations

import itertools
import uuid

import networkx as nx

from frostpilot.geo.network import RoadNetwork, edge_key
from frostpilot.schemas import Route


def _view(net: RoadNetwork, blocked: set[str], extra: dict | None = None) -> nx.DiGraph:
    g = net.graph
    if extra:
        g = net.graph.copy()
        for (a, b), data in extra.items():
            g.add_edge(a, b, **data)
    if not blocked:
        return g
    return nx.subgraph_view(g, filter_edge=lambda a, b: edge_key(a, b) not in blocked)


def _cost(a, b, d) -> float:
    return d.get("cost", d["length_m"])   # turnaround edges carry only length_m


def path_length(g: nx.DiGraph, path: list[str]) -> float:
    return float(sum(g.edges[a, b]["length_m"] for a, b in zip(path, path[1:])))


def shortest_path(net: RoadNetwork, src: str, dst: str, blocked: set[str] | None = None,
                  extra: dict | None = None) -> tuple[list[str], float] | None:
    """Preferred (lowest-cost) path and its TRUE length in metres."""
    g = _view(net, blocked or set(), extra)
    try:
        _, path = nx.single_source_dijkstra(g, src, dst, weight=_cost)
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return None
    return path, path_length(g, path)


def network_distances(net: RoadNetwork, src: str, blocked: set[str] | None = None,
                      extra: dict | None = None) -> dict[str, float]:
    g = _view(net, blocked or set(), extra)
    if src not in g:
        return {}
    return dict(nx.single_source_dijkstra_path_length(g, src, weight="length_m"))   # shortest metres (reachability, proximity)


def plan_route(net: RoadNetwork, start: str, targets: list[str], *, blocked: set[str] | None = None,
               return_to: str | None = None, max_distance_m: float = float("inf"),
               speed_mps: float = 6.0, extra: dict | None = None) -> Route:
    blocked = set(blocked or set())
    return_to = return_to or net.depot_node
    rid = f"RT-{uuid.uuid4().hex[:8]}"
    unknown = [t for t in targets if t not in net.graph]
    if unknown:
        return Route(route_id=rid, targets=targets, node_path=[], legs=[], total_distance_m=0, est_time_s=0,
                     avoided_edges=sorted(blocked), feasible=False, reason=f"unknown waypoints: {unknown}")

    best: tuple[float, list[list[str]], tuple[str, ...]] | None = None
    unreachable: set[str] = set()
    for order in itertools.permutations(targets):
        stops = [start, *order, return_to]
        legs, total, ok = [], 0.0, True
        for a, b in zip(stops, stops[1:]):
            sp = shortest_path(net, a, b, blocked, extra)
            if sp is None:
                ok = False
                unreachable.add(b)
                break
            legs.append(sp[0])
            total += sp[1]
        if ok and (best is None or total < best[0]):
            best = (total, legs, order)

    if best is None:
        return Route(route_id=rid, targets=targets, node_path=[], legs=[], total_distance_m=0, est_time_s=0,
                     avoided_edges=sorted(blocked), feasible=False,
                     reason=f"no path avoiding blocked edges to: {sorted(unreachable)}")
    total, legs, order = best
    node_path = [legs[0][0]] + [n for leg in legs for n in leg[1:]]
    feasible = total <= max_distance_m
    return Route(route_id=rid, targets=list(order), node_path=node_path, legs=legs,
                 total_distance_m=round(total, 1), est_time_s=round(total / speed_mps, 1),
                 avoided_edges=sorted(blocked), feasible=feasible,
                 reason="" if feasible else f"route {total:.0f} m exceeds distance budget {max_distance_m:.0f} m")
