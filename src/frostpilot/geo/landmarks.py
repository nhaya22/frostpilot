"""Named landmark road segments, resolved by LOCATION + street name instead of hard-coded ids.

Segment ids (SEG-0001 ...) are assigned when the network is rebuilt from OpenStreetMap and can shift when
OSM changes or the road-class filter changes. Scenarios, tests and the evaluation refer to real places
("the Duggan Bridge deck"), so they resolve those places here: the segment of the expected street that
lies closest to a surveyed point on it (each point was taken from the middle of that road piece).
"""
from __future__ import annotations

from shapely.geometry import Point

from frostpilot.geo.network import RoadNetwork, to_metric

# key: (lon, lat, street name, must_be_bridge)
LANDMARKS: dict[str, tuple[float, float, str, bool | None]] = {
    "HIGH_LEVEL_BRIDGE": (-113.511559, 53.529283, "109 Street NW", True),       # southbound only
    "HLB_SOUTH_ABUTMENT": (-113.512995, 53.525395, "109 Street NW", False),
    "WALTERDALE_BRIDGE": (-113.501701, 53.528380, "105 Street NW", True),       # northbound only
    "DUGGAN_BRIDGE": (-113.504725, 53.523193, "Saskatchewan Drive NW", True),
    "WALTERDALE_HILL": (-113.506703, 53.524337, "Walterdale Hill NW", False),   # steep, one-way
    "BELLAMY_HILL": (-113.498099, 53.534537, "Bellamy Hill NW", False),        # flat foot; the climb is north of the box
    "RIVER_VALLEY_RD": (-113.507120, 53.530976, "River Valley Road NW", False),  # two-way
    "RIVER_VALLEY_RD_E": (-113.502394, 53.530505, "River Valley Road NW", False),
    "WHYTE_AVE": (-113.501493, 53.518083, "Whyte Avenue NW", False),           # two-way, 104-106 St
    "WHYTE_AVE_WEST": (-113.509186, 53.518146, "Whyte Avenue NW", False),
    "GATEWAY_BLVD": (-113.495351, 53.520857, "Gateway Boulevard NW", False),
    "SASK_DR_WEST": (-113.508482, 53.523777, "Saskatchewan Drive NW", False),
    "SASK_DR_BLUFF": (-113.500682, 53.523244, "Saskatchewan Drive NW", False),
    "SASK_DR_EAST": (-113.494922, 53.523828, "Saskatchewan Drive NW", False),
    "STREET_109_NB": (-113.511988, 53.523479, "109 Street NW", False),
    "STREET_109_WHYTE_87": (-113.511995, 53.520828, "109 Street NW", False),
    "AVE_97_HILL": (-113.500225, 53.533911, "97 Avenue NW", False),
    "STREET_104_SB": (-113.497655, 53.520668, "104 Street NW", False),         # usual return route
    "STREET_106_RETURN": (-113.503481, 53.521385, "106 Street NW", False),     # usual way home after Sask Dr
}


def resolve(net: RoadNetwork, key: str, tolerance_m: float = 25.0) -> str:
    lon, lat, name, bridge = LANDMARKS[key]
    p = Point(*to_metric(lon, lat))
    best, best_d = None, float("inf")
    for sid, line in net.metric_lines.items():
        seg = net.segments[sid]
        if seg.name != name or (bridge is not None and seg.is_bridge != bridge):
            continue
        d = line.distance(p)
        if d < best_d:
            best, best_d = sid, d
    if best is None or best_d > tolerance_m:
        raise LookupError(f"landmark {key} ({name}) not found within {tolerance_m} m (best {best_d:.1f} m)")
    return best


def resolve_all(net: RoadNetwork) -> dict[str, str]:
    return {k: resolve(net, k) for k in LANDMARKS}


_cache: dict[str, dict[str, str]] = {}


def default_landmarks() -> dict[str, str]:
    """Landmarks resolved on the configured network (cached; used by tests and scripts)."""
    from frostpilot.config import get_settings
    from frostpilot.geo.network import load_from_settings
    cfg = get_settings()
    key = str(cfg.network_path)
    if key not in _cache:
        _cache[key] = resolve_all(load_from_settings(cfg))
    return _cache[key]
