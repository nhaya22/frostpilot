"""Build the FrostPilot road network from OpenStreetMap (real roads, ODbL).

Steps (all deterministic given the raw Overpass response):
  1. Fetch (or reuse) every drivable public road (motorway..residential, living_street, links; not
     service roads or access=private/no) in the study bbox
     via the Overpass API. Raw response is saved under data/raw/ (gitignored).
  2. Split every way at OSM nodes shared with another way (true intersections, exact topology
     from OSM node ids — no coordinate snapping) and at way ends.
  3. Merge chains through nodes where exactly two pieces meet and road attributes are unchanged
     (OSM splits ways for tagging reasons; those are not intersections).
     A change in bridge status, name, class or one-way direction always starts a new segment.
  4. Clip to the study bbox and keep the largest STRONGLY connected component of the directed
     graph (one-way rules respected), so every segment is reachable from the depot and back.
  5. Write data/networks/edmonton_river_valley.geojson with provenance per segment.

Usage:
  python scripts/build_osm_network.py            # uses cached raw file if present
  python scripts/build_osm_network.py --refresh  # re-download from Overpass
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx
import networkx as nx
from pyproj import Transformer
from shapely.geometry import LineString, Point, box

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "osm_edmonton_river_valley_all_roads.json"
OUT = ROOT / "data" / "networks" / "edmonton_river_valley.geojson"
BBOX = (53.512, -113.525, 53.536, -113.488)  # south, west, north, east
# Every public road a vehicle can legally drive. OSM tags many public park roads (Queen Elizabeth Park,
# Victoria Park, Kinsmen) as highway=service, so service ways are fetched too, but a service way is kept ONLY if
# it is not a driveway / parking aisle / drive-through / alley AND it matches a public (City or Province) road
# centreline in the City's open data. Tracks/paths and ways tagged access=private/no are never included.
CLASSES = ["motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street",
           "service", "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link"]
NO_ACCESS = {"private", "no", "customers", "delivery", "agricultural", "forestry", "emergency"}
# service=driveway is NOT excluded here: OSM mis-tags some public park roads (Victoria Park Road) as driveways;
# the City public-centreline match (SERVICE_MATCH_M) decides for every service way.
NOT_A_ROAD_SERVICE = {"parking_aisle", "drive-through", "alley", "emergency_access", "parking"}
MIRRORS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
           "https://overpass.private.coffee/api/interpreter"]
# Mirrors the City's snow-clearing priorities: arterials first, collectors next, residential last.
ROAD_CLASS = {"motorway": "arterial", "trunk": "arterial", "primary": "arterial", "secondary": "arterial",
              "tertiary": "collector", "unclassified": "local", "residential": "local", "living_street": "local",
              "service": "local"}
ROAD_CLASS.update({k + "_link": v for k, v in list(ROAD_CLASS.items())})

to_m = Transformer.from_crs("EPSG:4326", "EPSG:32612", always_xy=True)


def fetch(refresh: bool) -> dict:
    if RAW.exists() and not refresh:
        return json.loads(RAW.read_text())
    s, w, n, e = BBOX
    q = (f'[out:json][timeout:180];way["highway"~"^({"|".join(CLASSES)})$"]({s},{w},{n},{e});out body geom;')
    last = None
    for url in MIRRORS:
        try:
            r = httpx.post(url, data={"data": q}, timeout=240,
                           headers={"User-Agent": "FrostPilot-hackathon/0.1 (research prototype)"})
            if r.status_code == 200:
                d = r.json()
                d["_fetched_from"], d["_fetched_at"] = url, datetime.now(timezone.utc).isoformat(timespec="seconds")
                RAW.parent.mkdir(parents=True, exist_ok=True)
                RAW.write_text(json.dumps(d))
                return d
            last = f"{url}: HTTP {r.status_code}"
        except httpx.HTTPError as ex:
            last = f"{url}: {type(ex).__name__}"
    sys.exit(f"Overpass unavailable ({last})")


# Bare-earth elevation: NRCan HRDEM LiDAR DTM for Edmonton (AB-Edmonton-1m, 2018; buildings and trees removed),
# Open Government Licence - Canada. Only the study window is read (2 m overview) via HTTP range requests and
# cached under data/raw/dem/ (gitignored). A surface model (e.g. Copernicus GLO-30, a DSM) was tried first and
# rejected: it includes buildings, which produced fake grades beside tall buildings (e.g. 4.2 % on flat 112 St).
DEM_URL = "https://canelevation-dem.s3.ca-central-1.amazonaws.com/hrdem-lidar/AB-Edmonton-1m-dtm.tif"
DEM_CACHE = ROOT / "data" / "raw" / "dem" / "edmonton_lidar_dtm_2m.npy"
DEM_META = ROOT / "data" / "raw" / "dem" / "edmonton_lidar_dtm_2m.json"
DEM_ATTRIBUTION = ("Contains information licensed under the Open Government Licence - Canada: Natural Resources Canada, "
                   "High Resolution Digital Elevation Model (HRDEM), AB-Edmonton-1m LiDAR DTM (2018)")
_dem = {}


def _load_dem():
    if not _dem:
        import numpy as np
        if not DEM_CACHE.exists():
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from lib.remote_cog import read_window
            tr = Transformer.from_crs("EPSG:4326", "EPSG:3979", always_xy=True)
            s, w, n, e = BBOX
            pad = 0.006
            xs, ys = zip(*[tr.transform(x, y) for x in (w - pad, e + pad) for y in (s - pad, n + pad)])
            x_or, y_or, res = -1220485.0, 711738.0, 2.0   # full-res tiepoint; overview 1 = 2 m
            c0, r0 = int((min(xs) - x_or) / res), int((y_or - max(ys)) / res)
            cols, rows = int((max(xs) - min(xs)) / res) + 1, int((max(ys) - min(ys)) / res) + 1
            a, _ = read_window(DEM_URL, c0, r0, cols, rows, page_index=1)
            a[a < -1000] = np.nan
            DEM_CACHE.parent.mkdir(parents=True, exist_ok=True)
            np.save(DEM_CACHE, a)
            DEM_META.write_text(json.dumps({"crs": "EPSG:3979", "res": res, "x_origin": x_or + c0 * res,
                                            "y_origin": y_or - r0 * res, "source": DEM_URL, "overview_level": 1}))
        meta = json.loads(DEM_META.read_text())
        _dem.update(a=np.load(DEM_CACHE), **meta, tr=Transformer.from_crs("EPSG:4326", "EPSG:3979", always_xy=True))
    return _dem


def dem_elevation(lon: float, lat: float) -> float | None:
    """Bilinear interpolation of the 2 m bare-earth grid (pixel centres); None where the LiDAR has no data."""
    import math
    d = _load_dem()
    x, y = d["tr"].transform(lon, lat)
    fx = (x - d["x_origin"]) / d["res"] - 0.5
    fy = (d["y_origin"] - y) / d["res"] - 0.5
    x0, y0 = int(fx), int(fy)
    tx, ty = fx - x0, fy - y0
    a = d["a"]
    if not (0 <= x0 < a.shape[1] - 1 and 0 <= y0 < a.shape[0] - 1):
        return None   # outside the cached window
    z = (a[y0, x0] * (1 - tx) * (1 - ty) + a[y0, x0 + 1] * tx * (1 - ty)
         + a[y0 + 1, x0] * (1 - tx) * ty + a[y0 + 1, x0 + 1] * tx * ty)
    return None if math.isnan(z) else round(float(z), 2)


def fetch_elevations(points: dict[int, tuple[float, float]]) -> dict[int, float]:
    return {n: dem_elevation(*c) for n, c in points.items()}


GRADE_WINDOW_M = 60.0    # grade is measured over >= 60 m of the same street, centred on the segment
ABUTMENT_CLEARANCE_M = 20.0
SAMPLE_STEP_M = 5.0      # bare-earth DTM sampled every 5 m along the window; grade = least-squares slope


def fetch_point_elevations(pts: list[tuple[float, float]]) -> dict[str, float]:
    key = lambda c: f"{c[0]:.6f},{c[1]:.6f}"
    return {key(c): dem_elevation(*c) for c in pts}


def street_grades(kept, ways, coord, abutments, abut_pts) -> dict[int, float | None]:
    """Grade (%) per segment from the 2 m bare-earth LiDAR DTM.

    Every non-bridge street (same name, or the same OSM way if unnamed) is merged into one continuous line. The
    DTM is sampled every SAMPLE_STEP_M along a window of max(GRADE_WINDOW_M, segment length) centred on the
    segment's midpoint (so short pieces between side streets still get a meaningful grade), and the grade is the
    least-squares slope of elevation against distance. Omitted for bridges (the DTM shows the valley floor under
    the deck), for segments touching a bridge abutment, for windows reaching within ABUTMENT_CLEARANCE_M of an
    abutment, and for streets shorter than 40 m in total.
    """
    from shapely.ops import linemerge
    to_ll = Transformer.from_crs("EPSG:32612", "EPSG:4326", always_xy=True)
    groups = defaultdict(list)
    for w in ways:
        t = w["tags"]
        if t.get("bridge") == "yes":
            continue
        groups[t.get("name") or f"way{w['id']}"].append(LineString([to_m.transform(g["lon"], g["lat"]) for g in w["geometry"]]))
    lines = {k: list(getattr(m, "geoms", [m])) for k, v in groups.items() for m in [linemerge(v)]}
    plan, pts = {}, []
    for p in kept:
        t = p["tags"]
        if t.get("bridge") == "yes" or {p["nodes"][0], p["nodes"][-1]} & abutments:
            plan[id(p)] = None
            continue
        seg = LineString([to_m.transform(*coord[n]) for n in p["nodes"]])
        mid = seg.interpolate(0.5, normalized=True)
        cand = lines.get(t.get("name") or f"way{p['way_ids'][0]}", [])
        line = min(cand, key=lambda l: l.distance(mid), default=None)
        if line is None or line.distance(mid) > 2 or line.length < 40:
            plan[id(p)] = None
            continue
        pos, win = line.project(mid), max(GRADE_WINDOW_M, seg.length)
        a, b = max(0.0, pos - win / 2), min(line.length, pos + win / 2)
        if b - a < win:  # near a street end: slide the window so it keeps its full length where possible
            a, b = (0.0, min(line.length, win)) if a == 0 else (max(0.0, line.length - win), line.length)
        samples = [line.interpolate(a + (b - a) * i / max(1, round((b - a) / SAMPLE_STEP_M)))
                   for i in range(max(1, round((b - a) / SAMPLE_STEP_M)) + 1)]
        if abut_pts and any(min(q.distance(x) for x in abut_pts) < ABUTMENT_CLEARANCE_M for q in samples):
            plan[id(p)] = None
            continue
        lls = [to_ll.transform(q.x, q.y) for q in samples]
        plan[id(p)] = ([line.project(q) for q in samples], lls)
        pts += lls
    el = fetch_point_elevations(pts)
    k = lambda c: f"{c[0]:.6f},{c[1]:.6f}"
    out = {}
    for i, v in plan.items():
        if v is None:
            out[i] = None
            continue
        pairs = [(x, el[k(c)]) for x, c in zip(v[0], v[1]) if el[k(c)] is not None]
        if len(pairs) < 3:
            out[i] = None
            continue
        xs, zs = [x for x, _ in pairs], [z for _, z in pairs]
        mx, mz = sum(xs) / len(xs), sum(zs) / len(zs)
        slope = sum((x - mx) * (z - mz) for x, z in zip(xs, zs)) / sum((x - mx) ** 2 for x in xs)
        out[i] = round(100 * abs(slope), 1)
    return out


NOT_PUBLIC_M = 15.0
SERVICE_MATCH_M = 8.0


def drop_not_in_city_network(pieces, coord):
    """Cross-check every piece against the City of Edmonton Road Network centrelines (open data 9j8t-zm52).

    OSM also maps private drives and courtyard 'living streets' that the City does not treat as public roads.
    A piece whose median distance to the nearest PUBLIC City centreline (owned by the City or the Province, not an
    alley) exceeds NOT_PUBLIC_M is dropped. Divided roads (two OSM carriageways vs one City centreline) sit within
    ~5-10 m, so they are kept. Service ways must match more tightly (SERVICE_MATCH_M).
    """
    from shapely import STRtree
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from validate_network import fetch_city
    city = fetch_city(BBOX)
    lines = []
    for f in city["features"]:
        pr = f["properties"]
        if pr.get("responsible_party_description") == "Private Organization" or \
                "alley" in (pr.get("functional_class_code") or "").lower() or not f.get("geometry"):
            continue
        g = f["geometry"]
        parts = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        lines += [LineString([to_m.transform(*c) for c in part]) for part in parts]
    tree = STRtree(lines)
    s, w, n_, e = BBOX
    inside = box(*to_m.transform(w, s), *to_m.transform(e, n_))   # City data is only fetched for the study box
    keep, dropped = [], []
    for p in pieces:
        ml = LineString([to_m.transform(*coord[n]) for n in p["nodes"]])
        n = max(2, int(ml.length // 10) + 1)
        pts = [q for q in (ml.interpolate(i / (n - 1), normalized=True) for i in range(n)) if inside.contains(q)] or \
            [ml.interpolate(0.5, normalized=True)]
        ds = sorted(lines[tree.nearest(q)].distance(q) for q in pts)
        limit = SERVICE_MATCH_M if p["tags"].get("highway") == "service" else NOT_PUBLIC_M
        if ds[len(ds) // 2] > limit:
            dropped.append({"name": p["tags"].get("name") or f"unnamed {p['tags']['highway']}", "osm_way_ids": p["way_ids"],
                            "median_offset_m": round(ds[len(ds) // 2], 1), "highway": p["tags"].get("highway"),
                            "coords": [[round(coord[n][0], 7), round(coord[n][1], 7)] for n in p["nodes"]]})
        else:
            keep.append(p)
    return keep, dropped


def merge_chains(pieces: list[dict]) -> list[dict]:
    """Merge attribute-identical pieces through nodes where exactly two pieces meet (OSM splits ways for
    tagging reasons; those are not intersections). Run again after filtering, so junctions with ways that
    were later removed (private drives, campus roads) do not leave spurious splits."""
    def incident(ps):
        inc = defaultdict(list)
        for i, p in enumerate(ps):
            inc[p["nodes"][0]].append(i)
            inc[p["nodes"][-1]].append(i)
        return inc

    changed = True
    while changed:
        changed = False
        inc = incident(pieces)
        for nid, idx in inc.items():
            if len(idx) != 2 or idx[0] == idx[1]:
                continue
            p, q = pieces[idx[0]], pieces[idx[1]]
            if p["attr"] != q["attr"]:
                continue
            # align so that p ends at nid and q starts at nid
            if p["nodes"][-1] != nid:
                if p["dir"]:
                    p, q = q, p
                else:
                    p["nodes"] = p["nodes"][::-1]
            if p["nodes"][-1] != nid:
                continue
            if q["nodes"][0] != nid:
                if q["dir"]:
                    continue  # one-way pieces pointing against each other: never merge
                q["nodes"] = q["nodes"][::-1]
            if p["nodes"][0] == q["nodes"][-1]:
                continue  # would create a loop
            merged = {"nodes": p["nodes"] + q["nodes"][1:], "tags": p["tags"], "way_ids": sorted(set(p["way_ids"] + q["way_ids"])),
                      "dir": p["dir"], "attr": p["attr"]}
            pieces = [x for k, x in enumerate(pieces) if k not in idx] + [merged]
            changed = True
            break
    return pieces


EXCLUDED_OUT = ROOT / "data" / "networks" / "edmonton_river_valley_excluded.geojson"


def write_excluded_layer(not_public: list[dict], not_scc: list[dict]) -> None:
    """Map layer of OSM road pieces that are NOT in the operational network, with the reason, so the dashboard can
    draw them (greyed out) instead of leaving unexplained gaps. Never loaded into routing. Unnamed service ways
    (driveways, parking access) are omitted from the drawing to avoid clutter."""
    feats = []
    for reason, rows in (("not_public_per_city", not_public), ("no_round_trip", not_scc)):
        for x in rows:
            if x.get("highway") == "service" and x["name"].startswith("unnamed"):
                continue
            feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": x["coords"]},
                          "properties": {"name": x["name"], "reason": reason, "highway": x.get("highway"),
                                         "oneway": x.get("oneway"), "osm_way_ids": x["osm_way_ids"]}})
    EXCLUDED_OUT.write_text(json.dumps({"type": "FeatureCollection", "name": "excluded_road_pieces",
                                        "reasons": {"not_public_per_city": "OSM road the City of Edmonton does not list as a "
                                                    "public road (private drive, campus road, courtyard)",
                                                    "no_round_trip": "drivable only one way out of the study area (or "
                                                    "only via non-public roads): a rover could not return to the depot"},
                                        "features": feats}, indent=1))


def oneway_dir(tags: dict) -> int:
    """+1 forward only, -1 reverse only, 0 both directions."""
    ow = tags.get("oneway", "")
    if ow in ("yes", "true", "1") or tags.get("junction") in ("roundabout", "circular"):
        return 1
    if ow == "-1":
        return -1
    return 0


def attrs(tags: dict) -> tuple:
    return (tags.get("name", ""), tags["highway"].replace("_link", ""), tags.get("bridge") == "yes", oneway_dir(tags))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()
    raw = fetch(a.refresh)
    def drivable(t: dict) -> bool:
        return (t.get("highway") in CLASSES and t.get("area") != "yes"
                and t.get("access") not in NO_ACCESS and t.get("motor_vehicle") not in NO_ACCESS
                and t.get("motorcar") not in NO_ACCESS
                and not (t.get("highway") == "service" and (t.get("service") in NOT_A_ROAD_SERVICE
                                                             or t.get("access") == "permissive")))
    ways = [e for e in raw["elements"] if e["type"] == "way" and drivable(e["tags"])]

    # ---- 1. node usage -> split points
    use = defaultdict(int)
    coord: dict[int, tuple[float, float]] = {}
    for w in ways:
        for i, (nid, g) in enumerate(zip(w["nodes"], w["geometry"])):
            coord[nid] = (g["lon"], g["lat"])
            use[nid] += 1 if 0 < i < len(w["nodes"]) - 1 else 2  # ends always split
    pieces = []  # each: dict(nodes=[...], tags, way_ids)
    for w in ways:
        cur = [w["nodes"][0]]
        for nid in w["nodes"][1:]:
            cur.append(nid)
            if use[nid] >= 2:
                if len(cur) >= 2:
                    pieces.append({"nodes": cur, "tags": w["tags"], "way_ids": [w["id"]]})
                cur = [nid]
    # orient one-way pieces in their legal travel direction
    for p in pieces:
        if oneway_dir(p["tags"]) == -1:
            p["nodes"] = p["nodes"][::-1]
        p["dir"] = 1 if oneway_dir(p["tags"]) else 0
        p["attr"] = attrs(p["tags"])[:3] + (p["dir"],)

    # ---- 2. merge attribute-identical chains through degree-2 nodes
    pieces = merge_chains(pieces)

    # ---- 3. clip to bbox and keep largest strongly connected component
    s, w_, n, e = BBOX
    area = box(w_, s, e, n)
    # keep pieces that lie at least half inside the box, so blocks crossing the boundary are not lost
    def inside_share(p) -> float:
        ln = LineString([coord[n] for n in p["nodes"]])
        return ln.intersection(area).length / ln.length if ln.length else 0.0
    pieces = [p for p in pieces if inside_share(p) >= 0.5]
    pieces, not_public = drop_not_in_city_network(pieces, coord)
    g = nx.DiGraph()
    for i, p in enumerate(pieces):
        a_, b_ = p["nodes"][0], p["nodes"][-1]
        g.add_edge(a_, b_, i=i)
        if not p["dir"]:
            g.add_edge(b_, a_, i=i)
    scc = max(nx.strongly_connected_components(g), key=len)
    kept = [p for p in pieces if p["nodes"][0] in scc and p["nodes"][-1] in scc]
    dropped = len(pieces) - len(kept)
    kept = merge_chains(kept)   # heal splits left by removed ways
    not_scc = [{"name": p["tags"].get("name") or f"unnamed {p['tags']['highway']}", "osm_way_ids": p["way_ids"],
                "highway": p["tags"].get("highway"), "oneway": bool(p["dir"]),
                "coords": [[round(coord[n][0], 7), round(coord[n][1], 7)] for n in p["nodes"]]}
               for p in pieces if not (p["nodes"][0] in scc and p["nodes"][-1] in scc)]
    write_excluded_layer(not_public, not_scc)

    # ---- 4. output
    def sort_key(p):
        lon, lat = coord[p["nodes"][0]]
        return (p["tags"].get("name", "~"), round(-lat, 5), round(lon, 5))

    elev = fetch_elevations({n: coord[n] for p in kept for n in (p["nodes"][0], p["nodes"][-1])})
    # DEM (90 m) cannot resolve bridge decks or their abutments on fill next to bluffs: no grade there
    abutments = {n for p in kept if p["tags"].get("bridge") == "yes" for n in (p["nodes"][0], p["nodes"][-1])}
    abut_pts = [Point(to_m.transform(*coord[n])) for n in abutments]
    grades = street_grades(kept, ways, coord, abutments, abut_pts)
    feats = []
    for k, p in enumerate(sorted(kept, key=sort_key), start=1):
        ll = [[round(coord[x][0], 7), round(coord[x][1], 7)] for x in p["nodes"]]
        length = LineString([to_m.transform(*c) for c in ll]).length
        t = p["tags"]
        feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": ll}, "properties": {
            "segment_id": f"SEG-{k:04d}", "name": t.get("name") or f"unnamed {t['highway']}",
            "highway": t["highway"], "road_class": ROAD_CLASS[t["highway"]], "is_bridge": t.get("bridge") == "yes",
            "oneway": bool(p["dir"]), "from_osm_node": p["nodes"][0], "to_osm_node": p["nodes"][-1],
            "osm_way_ids": p["way_ids"], "length_m": round(length, 1), "lanes": t.get("lanes"),
            "maxspeed": t.get("maxspeed"), "elev_from_m": elev[p["nodes"][0]], "elev_to_m": elev[p["nodes"][-1]],
            # bridges span a valley: DEM endpoints do not describe deck grade, so grade is only reported for roads
            "grade_pct": grades[id(p)],
            "source": "OpenStreetMap", "is_synthetic": False}})
    OUT.write_text(json.dumps({
        "type": "FeatureCollection", "name": "edmonton_river_valley",
        "metadata": {"source": "OpenStreetMap contributors via Overpass API", "license": "ODbL 1.0",
                     "attribution": "© OpenStreetMap contributors (https://www.openstreetmap.org/copyright)",
                     "osm_base_timestamp": raw.get("osm3s", {}).get("timestamp_osm_base"),
                     "elevation_source": "NRCan HRDEM LiDAR DTM AB-Edmonton-1m (2018, bare earth), 2 m overview, bilinear. "
                                         "grade_pct = least-squares slope over max(60 m, segment length) of the same "
                                         "street centred on the segment; omitted for bridges and next to abutments",
                     "elevation_attribution": DEM_ATTRIBUTION,
                     "bbox_s_w_n_e": BBOX, "highway_classes": CLASSES, "synthetic": False,
                     "processing": "split at shared OSM nodes; merged attribute-identical chains; pieces at least half "
                                   "inside the bbox; dropped pieces absent from the City of Edmonton public road "
                                   f"centrelines (median offset > {NOT_PUBLIC_M:.0f} m, {SERVICE_MATCH_M:.0f} m for "
                                   "service ways); largest strongly connected component (one-way aware); re-merged",
                     "excluded_not_in_city_network": [{k: v for k, v in x.items() if k != "coords"} for x in not_public],
                     "dropped_not_strongly_connected": [{k: v for k, v in x.items() if k != "coords"} for x in not_scc],
                     "excluded_layer": EXCLUDED_OUT.name},
        "features": feats}, indent=1))
    br = [f["properties"]["name"] for f in feats if f["properties"]["is_bridge"]]
    print(f"excluded as not in the City public road network: {len(not_public)} pieces "
          f"({sum(1 for x in not_public if x['name'].startswith('unnamed service'))} unnamed service ways); named: "
          f"{sorted({x['name'] for x in not_public if not x['name'].startswith('unnamed')})}")
    print(f"ways={len(ways)} segments={len(feats)} dropped_outside_scc={dropped} "
          f"oneway={sum(f['properties']['oneway'] for f in feats)} bridges={len(br)} {sorted(set(br))}")
    print(f"total length {sum(f['properties']['length_m'] for f in feats) / 1000:.1f} km -> {OUT}")


if __name__ == "__main__":
    main()
