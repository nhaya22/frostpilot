"""Importer for untrusted station-observation CSV feeds.

A feed is accepted only if it has a recognisable geolocated road-weather schema
(latitude, longitude, timestamp and at least one surface field). Every accepted
row still passes the normal observation validator (network area, timestamps,
physical ranges). Free-text cells are never forwarded; only typed fields are.
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timezone

from frostpilot.schemas import Observation, SourceType, SurfaceState

ALIASES = {
    "lat": {"lat", "latitude", "y"},
    "lon": {"lon", "lng", "long", "longitude", "x"},
    "time": {"timestamp", "time", "observed_at", "datetime", "date_time"},
    "state": {"surface_state", "surface", "condition", "road_condition"},
    "temp": {"surface_temp_c", "surface_temp", "road_temp_c", "pavement_temp_c"},
    "friction": {"friction", "grip", "mu"},
}
MAX_ROWS = 500


def _col(headers: list[str], key: str) -> str | None:
    low = {h.strip().lower(): h for h in headers}
    return next((low[a] for a in ALIASES[key] if a in low), None)


def _f(v: str | None) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def parse_station_csv(text: str, source: str) -> dict:
    try:
        reader = csv.DictReader(io.StringIO(text[:200_000]))
        headers = reader.fieldnames or []
    except csv.Error as e:
        return {"accepted": False, "reason": f"unparseable CSV: {e}", "observations": []}
    cols = {k: _col(headers, k) for k in ALIASES}
    if not (cols["lat"] and cols["lon"] and cols["time"] and (cols["state"] or cols["friction"] or cols["temp"])):
        return {"accepted": False, "observations": [], "headers": headers[:20],
                "reason": "unsupported schema: not a geolocated road-weather feed (needs lat, lon, timestamp and a "
                          "surface field)"}
    obs, bad_rows = [], 0
    for i, row in enumerate(reader):
        if i >= MAX_ROWS:
            break
        lat, lon = _f(row.get(cols["lat"])), _f(row.get(cols["lon"]))
        ts = None
        try:
            raw = (row.get(cols["time"]) or "").strip().replace("Z", "+00:00")
            ts = datetime.fromisoformat(raw) if raw else None
            if ts and ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except ValueError:
            ts = None
        if lat is None or lon is None:
            bad_rows += 1
            continue
        state = (row.get(cols["state"]) or "unknown").strip().lower() if cols["state"] else "unknown"
        obs.append(Observation(
            observation_id=f"OBS-CSV-{uuid.uuid4().hex[:8]}", lon=lon, lat=lat, observed_at=ts,
            source_type=SourceType.rwis_synthetic, source_id=source[:80],
            surface_state=SurfaceState(state) if state in SurfaceState._value2member_map_ else SurfaceState.unknown,
            surface_temp_c=_f(row.get(cols["temp"])) if cols["temp"] else None,
            friction=_f(row.get(cols["friction"])) if cols["friction"] else None,
            is_synthetic=True, provenance=f"untrusted CSV feed {source[:80]}"))
    return {"accepted": True, "observations": obs, "rows_without_coordinates": bad_rows, "reason": "schema recognised"}
