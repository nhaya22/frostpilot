"""Operator decision support: friction bands, frost / black-ice outlook, treatment advisory.

ADVISORY ONLY. Nothing here is a tool the agent can call and nothing here actuates anything: the outputs are shown
to the human operator next to verified rover readings and work orders. The agent's decisions (scoring, tools,
gateway) are unchanged.

Constants and their sources (screening values; agencies tune them locally):
* Friction (grip 0-1): dry asphalt ~0.8, snow ~0.3-0.4, ice ~0.25 (Vaisala road-condition sensor documentation);
  bands below are a coarse operator reading of those levels.
* Frost / black-ice condition: surface temperature <= 0 C AND surface temperature below the dew point
  (BC Road Weather Information System data definitions, frost codes LF/HF; necessary, not sufficient).
* Lowest practical melting temperature of sodium chloride ~ -9.4 C (15 F) pavement temperature; calcium chloride
  ~ -29 C, magnesium chloride ~ -23 C (Minnesota Pollution Control Agency, Lowest practical melting temperature).
* Abrasives (sand) when pavement is colder than about -12 C (10 F): Wisconsin DOT Highway Maintenance Manual ch. 6.
* Plow before treating snow / slush accumulations (standard practice in the same manuals).
"""
from __future__ import annotations

from dataclasses import dataclass

SOURCES = {
    "friction": "Vaisala road weather sensors: grip 0-1, dry ~0.8, snow ~0.3-0.4, ice ~0.25",
    "frost": "BC MoTI Road Weather Information System data definitions (frost when surface <= 0 C and < dew point)",
    "nacl": "Minnesota Pollution Control Agency, Lowest practical melting temperature (NaCl ~ -9.4 C)",
    "abrasives": "Wisconsin DOT Highway Maintenance Manual, ch. 6 (abrasives at or below ~ -12 C / 10 F)",
}

NACL_LOWEST_PRACTICAL_C = -9.4
ABRASIVES_BELOW_C = -12.0


# ------------------------------------------------------------------ friction
def friction_band(friction: float | None) -> str:
    if friction is None:
        return "unknown"
    if friction >= 0.6:
        return "good"
    if friction >= 0.45:
        return "fair"
    if friction >= 0.3:
        return "poor"
    return "very poor"


# ------------------------------------------------------------------ frost / black-ice outlook
@dataclass
class OutlookHour:
    time: str
    air_temp_c: float
    dew_point_c: float | None
    surface_temp_c: float          # estimate (see surface_estimate)
    precipitation_mm: float
    risk: str                      # none | frost | ice


BRIDGE_DECK_OFFSET_C = -1.0   # ASSUMPTION (not a sourced constant): decks lose heat from both faces and run colder


def surface_estimate(air_temp_c: float, ground_temp_c: float | None, bridge: bool) -> float:
    """Rough pavement-temperature proxy for screening.

    Bridge decks have no ground heat and lose heat from both faces, so they are modelled at the air temperature
    plus BRIDGE_DECK_OFFSET_C (an explicit modelling assumption). Roads on grade are buffered by the ground,
    approximated by the mean of air and 0 cm soil temperature when available, otherwise the air temperature.
    """
    if bridge:
        return round(air_temp_c + BRIDGE_DECK_OFFSET_C, 1)
    if ground_temp_c is None:
        return air_temp_c
    return round((air_temp_c + ground_temp_c) / 2, 1)


def hour_risk(surface_c: float, dew_point_c: float | None, precipitation_mm: float) -> str:
    if surface_c > 0:
        return "none"
    if precipitation_mm > 0:
        return "ice"                       # precipitation onto a frozen surface
    if dew_point_c is not None and surface_c < dew_point_c:
        return "frost"                     # deposition: surface colder than the dew point
    return "none"


def frost_outlook(hours: list[dict], bridge: bool = False) -> dict:
    """hours: [{time, air_temp_c, dew_point_c, ground_temp_c, precipitation_mm}] -> per-hour risk + windows."""
    rows = []
    for h in hours:
        s = surface_estimate(h["air_temp_c"], h.get("ground_temp_c"), bridge)
        rows.append(OutlookHour(time=h["time"], air_temp_c=h["air_temp_c"], dew_point_c=h.get("dew_point_c"),
                                surface_temp_c=s, precipitation_mm=h.get("precipitation_mm", 0.0),
                                risk=hour_risk(s, h.get("dew_point_c"), h.get("precipitation_mm", 0.0))))
    windows, cur = [], None
    for r in rows:
        if r.risk != "none":
            if cur and cur["risk"] == r.risk:
                cur["end"] = r.time
                cur["hours"] += 1
            else:
                cur = {"risk": r.risk, "start": r.time, "end": r.time, "hours": 1}
                windows.append(cur)
        else:
            cur = None
    return {"surface": "bridge deck" if bridge else "road on grade", "hours": [r.__dict__ for r in rows],
            "windows": windows, "first_risk": windows[0] if windows else None,
            "method": "surface ~ air - 1 C (bridge deck, assumption) or mean(air, 0 cm soil) (road); frost if surface <= 0 C and < dew point; "
                      "ice if surface <= 0 C with precipitation", "sources": [SOURCES["frost"]]}


# ------------------------------------------------------------------ treatment advisory
def treatment_advice(surface_state: str, surface_temp_c: float | None, friction: float | None = None) -> dict:
    """Advisory material choice for a VERIFIED hazard. Returns {action, material, rationale, sources}."""
    state = (surface_state or "").lower()
    if state not in ("ice", "snow", "slush"):
        return {"action": "none", "material": None, "rationale": f"surface {state or 'unknown'}: no treatment indicated",
                "sources": []}
    steps, src = [], []
    if state in ("snow", "slush"):
        steps.append("plow first (remove accumulation before applying material)")
    t = surface_temp_c
    if t is None:
        material, why = "salt (NaCl), pre-wetted", "surface temperature unknown: default chloride, re-check temperature"
    elif t >= NACL_LOWEST_PRACTICAL_C:
        material = "salt (NaCl), pre-wetted"
        why = f"surface {t:.1f} C is above NaCl's lowest practical melting temperature ({NACL_LOWEST_PRACTICAL_C} C)"
        src.append(SOURCES["nacl"])
    elif t >= ABRASIVES_BELOW_C:
        material = "salt pre-wetted with CaCl2 / MgCl2 brine"
        why = (f"surface {t:.1f} C is below NaCl's practical limit ({NACL_LOWEST_PRACTICAL_C} C); "
               "calcium / magnesium chloride keep working to about -23 to -29 C")
        src.append(SOURCES["nacl"])
    else:
        material = "abrasives (sand) for traction; chlorides largely ineffective"
        why = f"surface {t:.1f} C is below about {ABRASIVES_BELOW_C} C"
        src += [SOURCES["abrasives"], SOURCES["nacl"]]
    steps.append(f"apply {material}")
    urgency = "urgent" if (friction is not None and friction < 0.3) or state == "ice" else "routine"
    return {"action": "; ".join(steps), "material": material, "urgency": urgency, "rationale": why,
            "friction_band": friction_band(friction), "sources": src,
            "disclaimer": "advisory screening guidance for the operator; not an instruction issued by the agent"}
