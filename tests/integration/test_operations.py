"""Operator features: mission history / replay data, segment explanation, KPIs, work-order queue with audited
operator actions and CSV export, shift hand-over report, frost outlook. All run against a real deterministic
mission on the real network (isolated temp DB)."""
import csv
import importlib
import io
import time

import pytest

from frostpilot.geo.landmarks import default_landmarks

L = default_landmarks()


def wait_idle(manager, timeout=90):
    end = time.time() + timeout
    while manager.busy() and time.time() < end:
        time.sleep(0.05)
    assert not manager.busy()


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    tmp = tmp_path_factory.mktemp("ops")
    mp.setenv("FROSTPILOT_DB", str(tmp / "ops.db"))
    mp.setenv("FROSTPILOT_TRACE_DIR", str(tmp / "tr"))
    mp.setenv("SIM_TIME_SCALE", "400")
    mp.setenv("SCHEDULER_INTERVAL_S", "0")
    import frostpilot.server as server
    server = importlib.reload(server)
    from fastapi.testclient import TestClient
    with TestClient(server.app) as c:
        r = c.post("/api/missions", json={"scenario": "malicious_notice", "policy": "deterministic"})
        assert r.status_code == 200, r.text
        wait_idle(server.manager)
        yield c, server, r.json()["mission_id"]
    mp.undo()


def test_mission_history_and_replay_data(api):
    c, _, mid = api
    lst = c.get("/api/missions").json()
    assert lst[0]["mission_id"] == mid and lst[0]["work_orders"] >= 1
    d = c.get(f"/api/missions/{mid}").json()
    snap = d["snapshot"]
    assert snap["scenario"] == "malicious_notice" and len(snap["rover_path"]) > 10 and snap["route"]["path"]
    assert snap["candidates"] and "verification" in snap["candidates"][0]
    assert d["steps"] and d["events"] and d["tool_stats"]["calls"] > 10
    rover = [o for o in d["observations"] if o["source_type"] == "rover_synthetic"]
    assert rover and all("friction_band" in o for o in rover)
    assert any("treatment_advice" in o for o in rover)          # verified hazards carry advisory treatment
    assert c.get("/api/missions/M-nope").status_code == 404


def test_segment_explanation(api):
    c, _, _ = api
    hlb = L["HIGH_LEVEL_BRIDGE"]
    d = c.get(f"/api/segments/{hlb}").json()
    assert d["is_bridge"] and d["status"] == "verified_hazard" and d["verification_age_h"] is not None
    a = d["latest_assessment"]
    assert a["rank"] <= 3 and {x["term"][0] for x in a["contributions"]} == set("RUIDE")
    e = next(x for x in a["contributions"] if x["term"].startswith("E"))
    assert e["value"] == 1.0                                       # the notice's ice report awaited verification
    assert abs(sum(x["contribution"] for x in a["contributions"]) - a["priority"]) < 0.2 or a["priority"] == 1.0
    assert c.get("/api/segments/SEG-9999").status_code == 404


def test_kpis(api):
    c, server, _ = api
    k = c.get("/api/kpis").json()
    assert k["segments"] == len(server.net.segments)
    assert k["verified_hazard"] >= 1 and k["verified_clear"] >= 1 and k["open_work_orders"] >= 1
    assert k["verified_hazard"] + k["verified_clear"] + k["unverified"] == k["segments"]


def test_work_order_queue_lifecycle_and_csv(api):
    c, server, mid = api
    wo = c.get("/api/work_orders", params={"status": "sandbox_open"}).json()[0]
    wid = wo["work_order_id"]
    bad = c.post(f"/api/work_orders/{wid}/status", json={"status": "closed_resolved"})
    assert bad.status_code == 409                                  # must be acknowledged first
    ok = c.post(f"/api/work_orders/{wid}/status", json={"status": "acknowledged", "note": "crew notified",
                                                        "operator": "shift-lead"})
    assert ok.status_code == 200 and ok.json()["status"] == "acknowledged"
    assert c.post(f"/api/work_orders/{wid}/status", json={"status": "closed_resolved"}).json()["status"] == "closed_resolved"
    acts = server.db.operator_actions(wid)
    assert [a["to_status"] for a in acts] == ["acknowledged", "closed_resolved"] and acts[0]["operator"] == "shift-lead"
    with pytest.raises(Exception):                                 # operator log is append-only
        server.db._tx("DELETE FROM operator_actions")
    rows = list(csv.DictReader(io.StringIO(c.get("/api/work_orders.csv").text)))
    assert rows and {"work_order_id", "road", "friction_band", "advice"} <= set(rows[0])
    assert any(r["work_order_id"] == wid and r["status"] == "closed_resolved" for r in rows)
    assert c.post(f"/api/work_orders/{wid}/status", json={"status": "bogus"}).status_code == 422


def test_work_order_status_locked_while_mission_runs(api):
    _, server, _ = api
    from frostpilot.schemas import Mission, WorkOrder, utcnow
    db = server.db
    db.create_mission(Mission(mission_id="M-live", run_id="r", trigger="t", mode="test", scenario="x"), "k-live")
    db.insert_work_order(WorkOrder(work_order_id="WO-live", mission_id="M-live", segment_id=L["DUGGAN_BRIDGE"],
                                   observation_id="OBS-x", priority="high", reason="t", status="sandbox_open",
                                   created_at=utcnow(), idempotency_key="k-wo-live"))
    with pytest.raises(ValueError):
        db.set_work_order_status("WO-live", "acknowledged", "op", "")
    db.abandon_stale_active("test cleanup")


def test_shift_report(api):
    c, _, mid = api
    r = c.get(f"/api/missions/{mid}/report.md")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    md = r.text
    assert f"mission {mid}" in md and "## Roads inspected" in md and "quarantined" in md
    assert "109 Street NW (bridge)" in md and "salt" in md.lower()


def test_frost_outlook_scenario(api):
    c, _, _ = api
    o = c.get("/api/outlook", params={"scenario": "freezing_normal"}).json()
    assert len(o["bridge"]["hours"]) == 24 and o["bridge"]["windows"]
    assert c.get("/api/outlook", params={"scenario": "../etc"}).status_code == 404
