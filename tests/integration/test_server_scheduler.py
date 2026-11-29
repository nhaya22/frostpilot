import dataclasses
import importlib
import time

import pytest

from frostpilot.config import get_settings
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.scheduler import MissionManager, Scheduler, SchedulerConfig
from frostpilot.storage.db import Database


def wait_idle(manager, timeout=60):
    end = time.time() + timeout
    while manager.busy() and time.time() < end:
        time.sleep(0.05)
    assert not manager.busy()


@pytest.fixture
def mgr(tmp_path):
    cfg = dataclasses.replace(get_settings(), db_path=tmp_path / "s.db", trace_dir=tmp_path / "tr",
                              sim_time_scale=400.0, weather_source="scenario")
    db = Database(cfg.db_path)
    m = MissionManager(cfg, db, KillSwitch(db))
    yield m
    wait_idle(m)
    db.close()


def test_scheduler_slots_and_duplicate_prevention(mgr):
    s = Scheduler(mgr, SchedulerConfig(enabled=True, interval_s=60, scenario="low_risk", policy="deterministic"))
    t0 = 6000.0  # slot 100
    assert s.tick(t0) == "scheduled:low_risk:100"
    wait_idle(mgr)
    assert s.tick(t0 + 5) is None            # same slot: not due again
    s._next = 0                              # force re-evaluation of the same slot -> duplicate key rejected
    assert s.tick(t0 + 10) is None and "duplicate" in s.status.last_decision
    assert s.tick(t0 + 60) == "scheduled:low_risk:101"
    wait_idle(mgr)
    keys = [m["trigger_key"] for m in mgr.db.recent_missions()]
    assert sorted(keys) == ["scheduled:low_risk:100", "scheduled:low_risk:101"]


def test_scheduler_skips_while_busy_and_after_estop(mgr):
    s = Scheduler(mgr, SchedulerConfig(enabled=True, interval_s=60, scenario="freezing_normal", policy="deterministic"))
    mgr.cfg = dataclasses.replace(mgr.cfg, sim_time_scale=5.0)
    assert s.tick(6000.0)
    assert s.tick(6060.0) is None and "already active" in s.status.last_decision
    mgr.ks.trip("test", source="test")
    wait_idle(mgr)
    assert mgr.last_result.state == "CANCELLED"
    assert s.tick(6120.0) is None and "emergency stop" in s.status.last_decision
    mgr.ks.reset(operator_confirmed=True)
    mgr.cfg = dataclasses.replace(mgr.cfg, sim_time_scale=400.0)
    assert s.tick(6180.0)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FROSTPILOT_DB", str(tmp_path / "api.db"))
    monkeypatch.setenv("FROSTPILOT_TRACE_DIR", str(tmp_path / "tr"))
    monkeypatch.setenv("SIM_TIME_SCALE", "400")
    monkeypatch.setenv("SCHEDULER_INTERVAL_S", "0")
    import frostpilot.server as server
    server = importlib.reload(server)
    from fastapi.testclient import TestClient
    with TestClient(server.app) as c:
        yield c, server
    wait_idle(server.manager)


def test_api_mission_lifecycle(client):
    c, server = client
    assert c.get("/").status_code == 200
    net = c.get("/api/network").json()
    assert 500 < len(net["geojson"]["features"]) < 600 and "OpenStreetMap" in net["attribution"]
    r = c.post("/api/missions", json={"scenario": "freezing_normal", "policy": "deterministic"})
    assert r.status_code == 200, r.text
    assert c.post("/api/missions", json={"scenario": "low_risk", "policy": "deterministic"}).status_code == 409
    wait_idle(server.manager)
    st = c.get("/api/state").json()
    assert st["mission"]["db"]["state"] == "COMPLETED"
    assert st["mission"]["work_orders"] and st["mission"]["work_orders"][0]["verified"]
    ev = c.get(f"/api/events?mission_id={st['mission']['mission_id']}").json()
    assert ev[0]["kind"] == "mission_start" and ev[-1]["kind"] == "mission_end"


def test_api_validation_and_estop(client):
    c, server = client
    assert c.post("/api/missions", json={"scenario": "../etc/passwd"}).status_code == 422
    assert c.post("/api/missions", json={"scenario": "nope", "policy": "deterministic"}).status_code == 404
    assert c.post("/api/scheduler", json={"enabled": True, "interval_s": 5}).status_code == 400
    ack = c.post("/api/estop", json={"reason": "api test"}).json()
    assert ack["source"] == "dashboard"
    assert c.post("/api/missions", json={"scenario": "low_risk", "policy": "deterministic"}).status_code == 409
    assert c.post("/api/estop/reset", json={"confirm": False}).status_code == 400
    assert c.post("/api/estop/reset", json={"confirm": True}).status_code == 200
    assert c.post("/api/missions", json={"scenario": "low_risk", "policy": "deterministic"}).status_code == 200


def test_scheduler_interval_change_does_not_force_a_run(mgr):
    s = Scheduler(mgr, SchedulerConfig(enabled=True, interval_s=60, scenario="low_risk", policy="deterministic"))
    assert s.tick(6000.0)                     # first run of slot 100
    wait_idle(mgr)
    s.configure(interval_s=120)               # only the interval changes
    assert s.tick(6010.0) is None             # no immediate extra run
    s.configure(scenario="freezing_normal")   # a different job does start promptly
    assert s.tick(6020.0) == "scheduled:freezing_normal:50"
    wait_idle(mgr)
    for i in range(80):
        s._note(f"n{i}")
    assert len(s.status.history) <= 50
