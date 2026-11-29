"""Road network loading and topology.

The bundled network is built from OpenStreetMap by scripts/build_osm_network.py and
validated against City of Edmonton centrelines by scripts/validate_network.py.

Topology comes from OSM node ids carried on each segment (`from_osm_node`,
`to_osm_node`), so intersections are exact. Networks without node ids fall back to
endpoint snapping within SNAP_M metres.

The routing graph is DIRECTED (one-way streets are respected). Every segment gets a
midpoint inspection waypoint node ("WP-<segment_id>"):

    from_node -> WP-<seg> -> to_node          (and the reverse if two-way)

Each directed edge stores its true curved geometry in metres (UTM 12N, EPSG:32612),
which the simulator follows and the dashboard draws.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import networkx as nx
from pyproj import Transformer
from shapely.geometry import LineString, Point
from shapely.ops import substring

from frostpilot.schemas import RoadClass, RoadSegment

METRIC_CRS = "EPSG:32612"
SNAP_M = 2.0
MIN_INSPECTABLE_M = 60.0   # junction stubs shorter than this are routable but not inspection targets
# Route-choice cost multipliers. An inspection vehicle stays on the arterial / collector network and only uses
# residential streets when it must (slower 40 km/h limit, and cutting through neighbourhoods is discouraged);
# living streets are shared pedestrian space. Distances reported to the agent are always true metres.
ROUTE_FACTOR = {"arterial": 1.0, "collector": 1.15, "local": 1.5}
ROUTE_FACTOR_HIGHWAY = {"living_street": 3.0}

_to_m = Transformer.from_crs("EPSG:4326", METRIC_CRS, always_xy=True)
_to_ll = Transformer.from_crs(METRIC_CRS, "EPSG:4326", always_xy=True)


def to_metric(lon: float, lat: float) -> tuple[float, float]:
    return _to_m.transform(lon, lat)


def to_lonlat(x: float, y: float) -> tuple[float, float]:
    return _to_ll.transform(x, y)


def edge_key(a: str, b: str) -> str:
    """Canonical undirected identifier of a road piece (an obstacle blocks both directions)."""
    return "|".join(sorted((a, b)))


@dataclass
class RoadNetwork:
    segments: dict[str, RoadSegment]
    graph: nx.DiGraph                      # nodes: lon, lat, x, y, kind; edges: length_m, segment_id, geom
    metric_lines: dict[str, LineString]
    depot_node: str
    source: str
    is_synthetic: bool
    inspectable: set[str]                  # segment ids eligible as inspection targets
    metadata: dict

    def node_lonlat(self, node: str) -> tuple[float, float]:
        d = self.graph.nodes[node]
        return d["lon"], d["lat"]

    def waypoints(self) -> list[str]:
        return [n for n, d in self.graph.nodes(data=True) if d["kind"] == "waypoint"]

    def segment_for_waypoint(self, wp: str) -> RoadSegment | None:
        sid = self.graph.nodes[wp].get("segment_id") if wp in self.graph else None
        return self.segments.get(sid) if sid else None

    def match_point(self, lon: float, lat: float, tolerance_m: float) -> tuple[str | None, float]:
        p = Point(*to_metric(lon, lat))
        best, best_d = None, float("inf")
        for sid, line in self.metric_lines.items():
            d = line.distance(p)
            if d < best_d:
                best, best_d = sid, d
        return (best, best_d) if best_d <= tolerance_m else (None, best_d)

    def metric_distance_to_segment(self, lon: float, lat: float, segment_id: str) -> float:
        return self.metric_lines[segment_id].distance(Point(*to_metric(lon, lat)))

    def bbox(self) -> tuple[float, float, float, float]:
        lons = [d["lon"] for _, d in self.graph.nodes(data=True)]
        lats = [d["lat"] for _, d in self.graph.nodes(data=True)]
        return min(lons), min(lats), max(lons), max(lats)

    def edge_geom(self, a: str, b: str) -> list[tuple[float, float]]:
        return self.graph.edges[a, b]["geom"]

    def path_latlng(self, nodes: list[str], extra: dict | None = None) -> list[list[float]]:
        """Follow true edge geometry along a node path; returns [[lat, lon], ...]."""
        if not nodes:
            return []
        out = []
        for a, b in zip(nodes, nodes[1:]):
            if self.graph.has_edge(a, b):
                pts = self.edge_geom(a, b)
            elif extra and (a, b) in extra:
                pts = extra[(a, b)]["geom"]
            else:
                continue
            for x, y in (pts if not out else pts[1:]):
                lon, lat = to_lonlat(x, y)
                out.append([round(lat, 6), round(lon, 6)])
        if not out:
            lon, lat = self.node_lonlat(nodes[0])
            out = [[round(lat, 6), round(lon, 6)]]
        return out

    def to_geojson(self) -> dict:
        feats = []
        for s in self.segments.values():
            feats.append({"type": "Feature",
                          "geometry": {"type": "LineString", "coordinates": [list(c) for c in s.coords]},
                          "properties": {"segment_id": s.segment_id, "name": s.name, "road_class": s.road_class.value,
                                         "is_bridge": s.is_bridge, "oneway": s.oneway, "waypoint_id": s.waypoint_id,
                                         "length_m": round(s.length_m, 1), "inspectable": s.segment_id in self.inspectable}})
        return {"type": "FeatureCollection", "features": feats}


def load_from_settings(cfg) -> "RoadNetwork":
    return load_network(cfg.network_path, cfg.depot_lonlat)


def nearest_intersection(g: nx.DiGraph, lon: float, lat: float) -> str:
    x, y = to_metric(lon, lat)
    cands = [(n, (d["x"] - x) ** 2 + (d["y"] - y) ** 2) for n, d in g.nodes(data=True) if d["kind"] == "intersection"]
    return min(cands, key=lambda t: t[1])[0]


def load_network(path: Path, depot_lonlat: tuple[float, float] | None = None) -> RoadNetwork:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    g = nx.DiGraph()
    segments: dict[str, RoadSegment] = {}
    lines: dict[str, LineString] = {}
    snapped: list[tuple[str, float, float]] = []

    def node_for(osm_id, x: float, y: float) -> str:
        if osm_id is not None:
            nid = f"N{osm_id}"
        else:
            nid = next((n for n, nx_, ny_ in snapped if (nx_ - x) ** 2 + (ny_ - y) ** 2 <= SNAP_M ** 2), None)
            if nid is None:
                nid = f"N{len(snapped) + 1:04d}"
                snapped.append((nid, x, y))
        if nid not in g:
            lon, lat = to_lonlat(x, y)
            g.add_node(nid, x=x, y=y, lon=lon, lat=lat, kind="intersection")
        return nid

    sources, synth = set(), set()
    for f in raw["features"]:
        geom = f["geometry"]
        if geom["type"] != "LineString" or len(geom["coordinates"]) < 2:
            continue
        p = f["properties"]
        sid = str(p["segment_id"])
        if sid in segments:
            raise ValueError(f"duplicate segment_id {sid}")
        coords = [(float(c[0]), float(c[1])) for c in geom["coordinates"]]
        mline = LineString([to_metric(lon, lat) for lon, lat in coords])
        if mline.length < 1.0:
            continue
        a = node_for(p.get("from_osm_node"), *mline.coords[0])
        b = node_for(p.get("to_osm_node"), *mline.coords[-1])
        if a == b:
            continue
        half = mline.length / 2
        first = list(substring(mline, 0, half).coords)
        second = list(substring(mline, half, mline.length).coords)
        mid = Point(first[-1])
        wp = f"WP-{sid}"
        mlon, mlat = to_lonlat(mid.x, mid.y)
        g.add_node(wp, x=mid.x, y=mid.y, lon=mlon, lat=mlat, kind="waypoint", segment_id=sid)
        oneway = bool(p.get("oneway", False))
        cost = half * ROUTE_FACTOR_HIGHWAY.get(p.get("highway", ""), ROUTE_FACTOR.get(p.get("road_class", "local"), 1.5))
        g.add_edge(a, wp, length_m=half, cost=cost, segment_id=sid, geom=first)
        g.add_edge(wp, b, length_m=half, cost=cost, segment_id=sid, geom=second)
        if not oneway:
            g.add_edge(b, wp, length_m=half, cost=cost, segment_id=sid, geom=second[::-1])
            g.add_edge(wp, a, length_m=half, cost=cost, segment_id=sid, geom=first[::-1])
        segments[sid] = RoadSegment(
            segment_id=sid, name=p.get("name", sid), road_class=RoadClass(p.get("road_class", "local")),
            is_bridge=bool(p.get("is_bridge", False)), oneway=oneway, grade_pct=p.get("grade_pct"), length_m=mline.length, from_node=a, to_node=b,
            waypoint_id=wp, coords=coords, source=p.get("source", "unknown"),
            is_synthetic=bool(p.get("is_synthetic", False)))
        lines[sid] = mline
        sources.add(segments[sid].source)
        synth.add(segments[sid].is_synthetic)

    if not segments:
        raise ValueError("network contains no usable segments")
    if depot_lonlat is not None:
        depot = nearest_intersection(g, *depot_lonlat)
    else:
        largest = max(nx.strongly_connected_components(g), key=len)
        depot = sorted(n for n in largest if g.nodes[n]["kind"] == "intersection")[0]
    # short junction stubs are routable but not targets; bridge decks are always targets whatever their length
    inspectable = {sid for sid, s in segments.items() if s.length_m >= MIN_INSPECTABLE_M or s.is_bridge}
    return RoadNetwork(segments=segments, graph=g, metric_lines=lines, depot_node=depot,
                       source=", ".join(sorted(sources)), is_synthetic=any(synth), inspectable=inspectable,
                       metadata=raw.get("metadata", {}))
