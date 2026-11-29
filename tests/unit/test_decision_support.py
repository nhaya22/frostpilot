"""Operator decision support: friction bands, frost / black-ice outlook, treatment advisory (advisory only)."""
from frostpilot.decision_support import (frost_outlook, friction_band, hour_risk, surface_estimate,
                                         treatment_advice)


def test_friction_bands():
    assert [friction_band(f) for f in (0.82, 0.5, 0.35, 0.22, None)] == ["good", "fair", "poor", "very poor", "unknown"]


def test_frost_rule_needs_freezing_surface_below_dew_point():
    assert hour_risk(-2.0, -1.0, 0.0) == "frost"     # surface below dew point and freezing
    assert hour_risk(-2.0, -3.0, 0.0) == "none"      # surface above dew point: no deposition
    assert hour_risk(1.0, 2.0, 0.0) == "none"        # not freezing
    assert hour_risk(-0.5, None, 0.4) == "ice"       # precipitation onto a frozen surface


def test_bridge_tracks_air_and_road_is_buffered_by_ground():
    assert surface_estimate(-4.0, 2.0, bridge=True) == -5.0      # deck runs colder than air (assumption)
    assert surface_estimate(-4.0, 2.0, bridge=False) == -1.0
    assert surface_estimate(-4.0, None, bridge=False) == -4.0


def test_outlook_windows_bridge_freezes_earlier_than_road():
    hours = [{"time": f"T{i:02d}", "air_temp_c": t, "dew_point_c": t + 0.5, "ground_temp_c": 2.0,
              "precipitation_mm": 0.0} for i, t in enumerate([3.0, 1.0, -1.0, -2.0, -3.0, 2.0])]
    road, bridge = frost_outlook(hours, bridge=False), frost_outlook(hours, bridge=True)
    assert bridge["first_risk"]["start"] == "T01" and bridge["windows"][0]["risk"] == "frost"   # deck at 0 C, dew 1.5 C
    assert road["first_risk"] is None or road["first_risk"]["start"] > "T02"


def test_treatment_by_surface_temperature():
    assert treatment_advice("dry", -5)["action"] == "none"
    assert "NaCl" in treatment_advice("ice", -4.0, 0.22)["material"]
    assert treatment_advice("ice", -4.0, 0.22)["urgency"] == "urgent"
    assert "CaCl2" in treatment_advice("ice", -10.5)["material"]
    assert "abrasives" in treatment_advice("ice", -15.0)["material"]
    snow = treatment_advice("snow", -3.0, 0.38)
    assert snow["action"].startswith("plow first") and snow["friction_band"] == "poor"
    assert "advisory" in snow["disclaimer"]


def test_bridge_frost_on_humid_cold_night_but_not_on_buffered_road():
    hours = [{"time": "T00", "air_temp_c": -3.0, "dew_point_c": -3.5, "ground_temp_c": 1.0, "precipitation_mm": 0.0}]
    assert frost_outlook(hours, bridge=True)["first_risk"]["risk"] == "frost"   # deck -4.0 < dew -3.5
    assert frost_outlook(hours, bridge=False)["first_risk"] is None             # road -1.0 > dew -3.5
