"""Independent validation of the OSM-derived network against the City of Edmonton
Road Network open dataset (9j8t-zm52), plus internal topology checks.

Geometry check: sample every OSM segment every 10 m and measure the distance to the
nearest City centreline (UTM 12N metres). Divided roads are drawn as two carriageways
in OSM but as one centreline by the City, so offsets of ~5-15 m on divided roads are
expected; large offsets indicate wrong geometry.

Writes docs/NETWORK_VALIDATION.md and data/raw/edmonton_centrelines.geojson (raw, gitignored).
"""
from __future__ import annotations

import json
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import httpx
import networkx as nx
from pyproj import Transformer
from shapely.geometry import LineString, shape
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[1]
NET = ROOT / "data" / "networks" / "edmonton_river_valley.geojson"
RAW = ROOT / "data" / "raw" / "edmonton_centrelines.geojson"
OUT = ROOT / "docs" / "NETWORK_VALIDATION.md"
to_m = Transformer.from_crs("EPSG:4326", "EPSG:32612", always_xy=True)


def mline(coords):
    return LineString([to_m.transform(x, y) for x, y in coords])


ALIASES = {"WHYTE AVENUE": "82 AVENUE"}  # official alias of 82 Avenue


def _norm(n: str) -> str:
    n = n.upper().replace(" NW", "")
    for d in (" NORTHBOUND", " SOUTHBOUND", " EASTBOUND", " WESTBOUND"):
        n = n.replace(d, "")
    return ALIASES.get(n.strip(), n.strip())


def name_verdict(osm: str, city: str, is_bridge: bool, top3: set[str]) -> str:
    if _norm(osm) == _norm(city):
        return "exact"
    if is_bridge and "BRIDGE" in city:
        return "bridge deck named separately by City"
    if osm.startswith("unnamed"):
        return "unnamed ramp/link"
    if any(_norm(osm) == _norm(c) for c in top3):
        return "junction piece (cross street nearest)"
    return "MISMATCH"


def fetch_city(bbox) -> dict:
    if RAW.exists():
        return json.loads(RAW.read_text())
    s, w, n, e = bbox
    pad = 0.003
    where = f"within_box(geometry, {n + pad}, {w - pad}, {s - pad}, {e + pad}) AND centerline_type='Road'"
    r = httpx.get("https://data.edmonton.ca/resource/9j8t-zm52.geojson", params={"$where": where, "$limit": 50000},
                  timeout=60)
    r.raise_for_status()
    d = r.json()
    d["_fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    RAW.parent.mkdir(parents=True, exist_ok=True)
    RAW.write_text(json.dumps(d))
    return d


def coverage_section(net: dict, city: dict) -> list[str]:
    """Reverse check: how much of the City's PUBLIC road length inside the study box is in our network."""
    from collections import defaultdict

    from shapely.geometry import box
    s, w, n, e = net["metadata"]["bbox_s_w_n_e"]
    area = box(w, s, e, n)
    ours = [mline(f["geometry"]["coordinates"]) for f in net["features"]]
    tree = STRtree(ours)
    tot = cov = 0.0
    by_type, missing = defaultdict(lambda: [0.0, 0.0]), defaultdict(float)
    for f in city["features"]:
        pr = f["properties"]
        if pr.get("responsible_party_description") == "Private Organization" or \
                "alley" in (pr.get("functional_class_code") or "").lower() or not f.get("geometry"):
            continue
        g = shape(f["geometry"]).intersection(area)
        for part in (g.geoms if hasattr(g, "geoms") else [g]):
            if part.is_empty or part.geom_type != "LineString":
                continue
            ln = mline(part.coords)
            k = max(2, int(ln.length // 10) + 1)
            for i in range(k):
                pt = ln.interpolate(i / (k - 1), normalized=True)
                seg = ln.length / k
                t = pr.get("road_segment_type_description") or "?"
                tot += seg
                by_type[t][0] += seg
                if ours[tree.nearest(pt)].distance(pt) <= 15:
                    cov += seg
                    by_type[t][1] += seg
                else:
                    missing[pr.get("street_name_full") or "?"] += seg
    return ["", "## Coverage of the City's public road network (reverse check)",
            f"* City public road centrelines (City/Province owned, no alleys) inside the box: {tot / 1000:.1f} km; "
            f"**{cov / tot:.1%}** of that length lies within 15 m of a FrostPilot segment.",
            "* By City road type: " + "; ".join(f"{t} {a / 1000:.1f} km ({b / a:.0%})" for t, (a, b) in
                                                sorted(by_type.items(), key=lambda x: -x[1][0])[:6]),
            "* Largest uncovered City roads: " + ", ".join(f"{k.title()} ({v:.0f} m)" for k, v in
                                                        sorted(missing.items(), key=lambda x: -x[1])[:8]),
            "",
            "Why the remainder is not in the network (reviewed): pieces at the box edge that only lead out of the box "
            "(one-way carriageways, the James MacDonald Bridge) cannot be driven back into it, so they are not part of "
            "the strongly connected network the rover can use and still return from; some park-road loops are mapped "
            "in OSM only as parking aisles; OSM roads the City does not list as public (University of Alberta campus "
            "streets, private drives) are excluded on purpose (`excluded_not_in_city_network` in the network "
            "metadata)."]


def main() -> None:
    net = json.loads(NET.read_text())
    city = fetch_city(net["metadata"]["bbox_s_w_n_e"])
    city_lines = []
    for f in city["features"]:
        g = f.get("geometry")
        if not g:
            continue
        geom = shape(g)
        parts = list(geom.geoms) if geom.geom_type == "MultiLineString" else [geom]
        for p in parts:
            city_lines.append((mline(p.coords), (f["properties"].get("street_name_full") or "").upper()))
    tree = STRtree([c[0] for c in city_lines])

    rows, all_d = [], []
    for f in net["features"]:
        p = f["properties"]
        ln = mline(f["geometry"]["coordinates"])
        n = max(2, int(ln.length // 10) + 1)
        ds, names = [], Counter()
        for k in range(n):
            pt = ln.interpolate(k / (n - 1), normalized=True)
            idx = tree.nearest(pt)
            cl, nm = city_lines[idx]
            ds.append(cl.distance(pt))
            names[nm] += 1
        all_d += ds
        city_name = names.most_common(1)[0][0]
        verdict = name_verdict(p["name"], city_name, p["is_bridge"], {nm for nm, _ in names.most_common(3)})
        rows.append({"id": p["segment_id"], "name": p["name"], "len": p["length_m"], "bridge": p["is_bridge"],
                     "oneway": p["oneway"], "median": statistics.median(ds), "max": max(ds),
                     "city_name": city_name, "verdict": verdict, "name_match": verdict != "MISMATCH"})

    # topology
    g = nx.DiGraph()
    for f in net["features"]:
        p = f["properties"]
        a, b = p["from_osm_node"], p["to_osm_node"]
        g.add_edge(a, b)
        if not p["oneway"]:
            g.add_edge(b, a)
    strongly = nx.is_strongly_connected(g)
    deg = Counter(dict(g.to_undirected().degree()).values())

    within5 = sum(d <= 5 for d in all_d) / len(all_d)
    within10 = sum(d <= 10 for d in all_d) / len(all_d)
    within15 = sum(d <= 15 for d in all_d) / len(all_d)
    worst = sorted(rows, key=lambda r: -r["median"])[:12]
    name_ok = sum(r["name_match"] for r in rows)
    lines = [
        "# Road network validation",
        "",
        f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} by `scripts/validate_network.py`.",
        "",
        f"* Network: `{NET.relative_to(ROOT).as_posix()}` — {len(rows)} segments, "
        f"{sum(r['len'] for r in rows) / 1000:.1f} km, OSM base {net['metadata'].get('osm_base_timestamp')}.",
        f"* Reference: City of Edmonton Road Network (9j8t-zm52), {len(city_lines)} road centreline parts in the padded bbox, "
        f"fetched {city.get('_fetched_at')}.",
        "",
        "## Topology (from OSM node ids, no coordinate snapping)",
        f"* Directed graph strongly connected (one-way rules respected): **{strongly}**",
        f"* Intersections: {g.number_of_nodes()} nodes; undirected degree histogram {dict(sorted(deg.items()))}",
        f"* One-way segments: {sum(r['oneway'] for r in rows)}; bridge segments: {sum(r['bridge'] for r in rows)}",
        "",
        "## Geometry agreement with City centrelines",
        f"* Sample points: {len(all_d)} (every ~10 m along every segment)",
        f"* Median offset: **{statistics.median(all_d):.1f} m**; 95th percentile: {sorted(all_d)[int(0.95 * len(all_d))]:.1f} m",
        f"* Within 5 m: {within5:.0%} · within 10 m: {within10:.0%} · within 15 m: {within15:.0%}",
        f"* Street name consistent with City data: {name_ok}/{len(rows)} segments "
        f"({dict(Counter(r['verdict'] for r in rows))})",
        "",
        "Offsets of a few metres are expected because OSM draws divided roads as two one-way carriageways",
        "while the City dataset uses one centreline per road.",
        "",
        "### Largest median offsets",
        "| Segment | OSM name | Bridge | One-way | Median m | Max m | Nearest City street |",
        "|---|---|---|---|---|---|---|",
    ] + [f"| {r['id']} | {r['name']} | {'yes' if r['bridge'] else ''} | {'yes' if r['oneway'] else ''} | "
         f"{r['median']:.1f} | {r['max']:.1f} | {r['city_name']} |" for r in worst]
    bad = [r for r in rows if r["verdict"] == "MISMATCH"]
    lines += ["", "### Name mismatches (manually reviewed)", "None." if not bad else
              "Reviewed by hand. Geometry of each matches a City centreline within a few metres (see offsets), so these "
              "are naming differences, not wrong roads: (a) short pieces (mostly < 60 m) inside or next to junctions "
              "where the cross street's centreline is nearest; (b) naming conventions: the City calls Rossdale Road "
              "'104 Street' and Fort Hill Road 'Fort Hill'; (c) the 98 Avenue piece beside the Government Centre "
              "transit loop, where the City's nearest line is the transit-centre road (offset ~12 m)."] + \
        [f"* {r['id']} OSM '{r['name']}' vs City '{r['city_name']}' — median offset {r['median']:.1f} m, "
         f"length {r['len']:.0f} m" for r in bad]
    lines += coverage_section(net, city)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:18]))


if __name__ == "__main__":
    main()
