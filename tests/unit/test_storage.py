import sqlite3

import pytest

from frostpilot.schemas import (AuditEvent, Mission, MissionState, Observation, SourceType, WorkOrder, utcnow)
from frostpilot.storage.db import Database


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


def _obs():
    return Observation(observation_id="O1", lon=-113.5, lat=53.5, observed_at=utcnow(),
                       source_type=SourceType.rover_synthetic, source_id="r")


def test_observations_append_only(db):
    db.insert_observation(_obs())
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        db.conn.execute("DELETE FROM observations")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        db.conn.execute("UPDATE observations SET friction=0")


def test_events_append_only(db):
    db.log_event(AuditEvent(run_id="R", mission_id="M", kind="decision"))
    with pytest.raises(sqlite3.DatabaseError):
        db.conn.execute("DELETE FROM agent_events")


def test_single_active_mission_and_duplicate_trigger(db):
    m1 = Mission(mission_id="M1", run_id="R1", trigger="manual", mode="t", scenario="s")
    db.create_mission(m1, "k1")
    with pytest.raises(sqlite3.IntegrityError):
        db.create_mission(Mission(mission_id="M2", run_id="R2", trigger="manual", mode="t", scenario="s"), "k2")
    db.finish_mission("M1", MissionState.COMPLETED, "ok", "done")
    with pytest.raises(sqlite3.IntegrityError):
        db.create_mission(Mission(mission_id="M3", run_id="R3", trigger="manual", mode="t", scenario="s"), "k1")
    db.create_mission(Mission(mission_id="M4", run_id="R4", trigger="manual", mode="t", scenario="s"), "k4")
    assert db.active_mission()["mission_id"] == "M4"


def test_duplicate_work_order_rejected(db):
    wo = WorkOrder(work_order_id="W1", mission_id="M", segment_id="S", observation_id="O", priority="high",
                   reason="r", created_at=utcnow(), idempotency_key="M:S")
    db.insert_work_order(wo)
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_work_order(wo.model_copy(update={"work_order_id": "W2"}))
    assert db.get_work_order("W1")["status"] == "sandbox_open"


def test_estop_kv(db):
    assert not db.estop_active()
    db.set_kv("estop", {"active": True})
    assert db.estop_active()
