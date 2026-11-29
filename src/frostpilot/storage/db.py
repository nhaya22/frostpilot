"""SQLite persistence.

* Parameterized queries only; all writes in transactions.
* Audit tables (observations, tool_calls, agent_events, policy_violations) are
  append-only: SQL triggers abort any UPDATE or DELETE.
* Unique constraints prevent duplicate missions (trigger_key), more than one
  active mission, and duplicate work orders (segment+mission, idempotency_key).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from frostpilot.schemas import AuditEvent, Mission, MissionState, Observation, WorkOrder, utcnow

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS road_segments (
  segment_id TEXT PRIMARY KEY,
  name TEXT, road_class TEXT,
  status TEXT NOT NULL DEFAULT 'unverified',     -- unverified | verified_clear | verified_hazard
  last_observation_id TEXT, last_surface_state TEXT, last_inspected_at TEXT, updated_by_mission TEXT
);
CREATE TABLE IF NOT EXISTS observations (
  observation_id TEXT PRIMARY KEY, mission_id TEXT, segment_id TEXT, lon REAL, lat REAL,
  observed_at TEXT, source_type TEXT, source_id TEXT, surface_state TEXT, surface_temp_c REAL,
  friction REAL, quality TEXT, quality_flags TEXT, is_synthetic INTEGER, provenance TEXT, recorded_at TEXT
);
CREATE TABLE IF NOT EXISTS missions (
  mission_id TEXT PRIMARY KEY, run_id TEXT, trigger TEXT, trigger_key TEXT UNIQUE, mode TEXT, scenario TEXT,
  state TEXT, active INTEGER, started_at TEXT, ended_at TEXT, outcome TEXT, summary TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_mission ON missions(active) WHERE active = 1;
CREATE TABLE IF NOT EXISTS mission_steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT, ts TEXT, from_state TEXT, to_state TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS tool_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT, call_id TEXT, ts TEXT, tool TEXT, arguments TEXT,
  ok INTEGER, denied INTEGER, error TEXT, result_summary TEXT, duration_ms REAL
);
CREATE TABLE IF NOT EXISTS work_orders (
  work_order_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, segment_id TEXT NOT NULL, observation_id TEXT NOT NULL,
  priority TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE, UNIQUE(segment_id, mission_id)
);
CREATE TABLE IF NOT EXISTS agent_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, mission_id TEXT, seq INTEGER, ts TEXT, kind TEXT,
  state TEXT, tool TEXT, payload TEXT
);
CREATE TABLE IF NOT EXISTS policy_violations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT, ts TEXT, tool TEXT, arguments TEXT, rule TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS scheduler_state (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS mission_snapshots (
  mission_id TEXT PRIMARY KEY, ts TEXT, payload TEXT    -- weather, candidates, route, rover path at mission end
);
CREATE TABLE IF NOT EXISTS operator_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, operator TEXT, target_type TEXT, target_id TEXT,
  action TEXT, from_status TEXT, to_status TEXT, note TEXT
);
"""

APPEND_ONLY = ["observations", "tool_calls", "agent_events", "policy_violations", "mission_steps",
               "mission_snapshots", "operator_actions"]
# operator work-order lifecycle (sandbox): the agent only ever creates 'sandbox_open'
WORK_ORDER_TRANSITIONS = {"sandbox_open": {"acknowledged", "dismissed"},
                          "acknowledged": {"closed_resolved", "dismissed"}}


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        for t in APPEND_ONLY:
            for op in ("UPDATE", "DELETE"):
                self.conn.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                    f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;")

    # ------------------------------------------------------------------ helpers
    def _tx(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                cur = self.conn.execute(sql, params)
                self.conn.execute("COMMIT")
                return cur
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def _q(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    # ------------------------------------------------------------------ kv / estop
    def set_kv(self, key: str, value: Any) -> None:
        self._tx("INSERT INTO scheduler_state(key,value,updated_at) VALUES(?,?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                 (key, json.dumps(value), _iso(utcnow())))

    def get_kv(self, key: str, default: Any = None) -> Any:
        rows = self._q("SELECT value FROM scheduler_state WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def estop_active(self) -> bool:
        return bool(self.get_kv("estop", {}).get("active", False))

    # ------------------------------------------------------------------ segments
    def seed_segments(self, segments) -> None:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                for s in segments:
                    self.conn.execute("INSERT OR IGNORE INTO road_segments(segment_id,name,road_class) VALUES(?,?,?)",
                                      (s.segment_id, s.name, s.road_class.value))
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def update_segment(self, segment_id: str, status: str, obs: Observation, mission_id: str) -> None:
        cur = self._tx("UPDATE road_segments SET status=?, last_observation_id=?, last_surface_state=?, "
                       "last_inspected_at=?, updated_by_mission=? WHERE segment_id=?",
                       (status, obs.observation_id, obs.surface_state.value, _iso(obs.observed_at), mission_id, segment_id))
        if cur.rowcount != 1:
            raise KeyError(f"segment {segment_id} not found")

    def get_segment_state(self, segment_id: str) -> dict | None:
        r = self._q("SELECT * FROM road_segments WHERE segment_id=?", (segment_id,))
        return r[0] if r else None

    def all_segment_states(self) -> list[dict]:
        return self._q("SELECT * FROM road_segments ORDER BY segment_id")

    # ------------------------------------------------------------------ observations
    def insert_observation(self, o: Observation) -> None:
        self._tx("INSERT OR IGNORE INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (o.observation_id, o.mission_id, o.segment_id, o.lon, o.lat, _iso(o.observed_at), o.source_type.value,
                  o.source_id, o.surface_state.value, o.surface_temp_c, o.friction, o.quality.value,
                  json.dumps(o.quality_flags), int(o.is_synthetic), o.provenance, _iso(utcnow())))

    def get_observation(self, observation_id: str) -> dict | None:
        r = self._q("SELECT * FROM observations WHERE observation_id=?", (observation_id,))
        return r[0] if r else None

    def observations_for_mission(self, mission_id: str) -> list[dict]:
        return self._q("SELECT * FROM observations WHERE mission_id=? ORDER BY recorded_at", (mission_id,))

    def recent_rover_observations(self, since_iso: str) -> list[dict]:
        return self._q("SELECT * FROM observations WHERE source_type='rover_synthetic' AND observed_at>=?", (since_iso,))

    # ------------------------------------------------------------------ missions
    def create_mission(self, m: Mission, trigger_key: str) -> None:
        """Raises sqlite3.IntegrityError on duplicate trigger_key or an already-active mission."""
        self._tx("INSERT INTO missions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                 (m.mission_id, m.run_id, m.trigger, trigger_key, m.mode, m.scenario, m.state.value, 1,
                  _iso(m.started_at), None, None, None))

    def set_mission_state(self, mission_id: str, frm: MissionState, to: MissionState, reason: str) -> None:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute("UPDATE missions SET state=? WHERE mission_id=?", (to.value, mission_id))
                self.conn.execute("INSERT INTO mission_steps(mission_id,ts,from_state,to_state,reason) VALUES(?,?,?,?,?)",
                                  (mission_id, _iso(utcnow()), frm.value, to.value, reason))
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def finish_mission(self, mission_id: str, state: MissionState, outcome: str, summary: str) -> None:
        self._tx("UPDATE missions SET state=?, active=NULL, ended_at=?, outcome=?, summary=? WHERE mission_id=?",
                 (state.value, _iso(utcnow()), outcome, summary, mission_id))

    def get_mission(self, mission_id: str) -> dict | None:
        r = self._q("SELECT * FROM missions WHERE mission_id=?", (mission_id,))
        return r[0] if r else None

    def active_mission(self) -> dict | None:
        r = self._q("SELECT * FROM missions WHERE active=1")
        return r[0] if r else None

    def recent_missions(self, limit: int = 20) -> list[dict]:
        return self._q("SELECT * FROM missions ORDER BY started_at DESC LIMIT ?", (limit,))

    def abandon_stale_active(self, reason: str) -> int:
        """Crash recovery: mark missions left active by a dead process as FAILED."""
        cur = self._tx("UPDATE missions SET state='FAILED', active=NULL, ended_at=?, outcome='abandoned', summary=? "
                       "WHERE active=1", (_iso(utcnow()), reason))
        return cur.rowcount

    # ------------------------------------------------------------------ work orders
    def insert_work_order(self, wo: WorkOrder) -> None:
        self._tx("INSERT INTO work_orders VALUES(?,?,?,?,?,?,?,?,?)",
                 (wo.work_order_id, wo.mission_id, wo.segment_id, wo.observation_id, wo.priority, wo.reason,
                  wo.status, _iso(wo.created_at), wo.idempotency_key))

    def get_work_order(self, work_order_id: str) -> dict | None:
        r = self._q("SELECT * FROM work_orders WHERE work_order_id=?", (work_order_id,))
        return r[0] if r else None

    def find_work_order(self, segment_id: str, mission_id: str) -> dict | None:
        r = self._q("SELECT * FROM work_orders WHERE segment_id=? AND mission_id=?", (segment_id, mission_id))
        return r[0] if r else None

    def work_orders(self, limit: int = 50, status: str | None = None, mission_id: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM work_orders WHERE 1=1", []
        if status:
            sql, params = sql + " AND status=?", params + [status]
        if mission_id:
            sql, params = sql + " AND mission_id=?", params + [mission_id]
        return self._q(sql + " ORDER BY created_at DESC LIMIT ?", tuple(params + [limit]))

    def set_work_order_status(self, work_order_id: str, to_status: str, operator: str, note: str) -> dict:
        """Operator lifecycle step, recorded in the append-only operator_actions table.

        Only allowed once the mission that created the order has ended (the agent verifies its own orders while the
        mission runs), and only along WORK_ORDER_TRANSITIONS. Raises ValueError otherwise."""
        with self._lock:
            wo = self.get_work_order(work_order_id)
            if wo is None:
                raise KeyError(work_order_id)
            m = self.get_mission(wo["mission_id"])
            if m and m["active"]:
                raise ValueError("the mission that created this work order is still running")
            if to_status not in WORK_ORDER_TRANSITIONS.get(wo["status"], set()):
                raise ValueError(f"cannot move a work order from '{wo['status']}' to '{to_status}'")
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute("UPDATE work_orders SET status=? WHERE work_order_id=?", (to_status, work_order_id))
                self.conn.execute("INSERT INTO operator_actions(ts,operator,target_type,target_id,action,from_status,"
                                  "to_status,note) VALUES(?,?,?,?,?,?,?,?)",
                                  (_iso(utcnow()), operator, "work_order", work_order_id, f"set_status:{to_status}",
                                   wo["status"], to_status, note))
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
            return self.get_work_order(work_order_id)

    def operator_actions(self, target_id: str | None = None, limit: int = 200) -> list[dict]:
        if target_id:
            return self._q("SELECT * FROM operator_actions WHERE target_id=? ORDER BY id", (target_id,))
        return self._q("SELECT * FROM operator_actions ORDER BY id DESC LIMIT ?", (limit,))

    # ------------------------------------------------------------------ mission history
    def save_snapshot(self, mission_id: str, payload: dict) -> None:
        self._tx("INSERT OR IGNORE INTO mission_snapshots(mission_id,ts,payload) VALUES(?,?,?)",
                 (mission_id, _iso(utcnow()), json.dumps(payload, default=str)))

    def get_snapshot(self, mission_id: str) -> dict | None:
        r = self._q("SELECT payload FROM mission_snapshots WHERE mission_id=?", (mission_id,))
        return json.loads(r[0]["payload"]) if r else None

    def mission_steps(self, mission_id: str) -> list[dict]:
        return self._q("SELECT * FROM mission_steps WHERE mission_id=? ORDER BY id", (mission_id,))

    def tool_calls(self, mission_id: str) -> list[dict]:
        return self._q("SELECT * FROM tool_calls WHERE mission_id=? ORDER BY id", (mission_id,))

    def segment_observations(self, segment_id: str, limit: int = 30) -> list[dict]:
        return self._q("SELECT * FROM observations WHERE segment_id=? ORDER BY observed_at DESC LIMIT ?",
                       (segment_id, limit))

    # ------------------------------------------------------------------ audit
    def log_tool_call(self, mission_id: str, call_id: str, tool: str, args: dict, ok: bool, denied: bool,
                      error: str | None, summary: str | None, duration_ms: float) -> None:
        self._tx("INSERT INTO tool_calls(mission_id,call_id,ts,tool,arguments,ok,denied,error,result_summary,duration_ms) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (mission_id, call_id, _iso(utcnow()), tool, json.dumps(args, default=str), int(ok), int(denied),
                  error, summary, duration_ms))

    def log_violation(self, mission_id: str | None, tool: str, args: dict, rule: str, detail: str) -> None:
        self._tx("INSERT INTO policy_violations(mission_id,ts,tool,arguments,rule,detail) VALUES(?,?,?,?,?,?)",
                 (mission_id, _iso(utcnow()), tool, json.dumps(args, default=str), rule, detail))

    def log_event(self, ev: AuditEvent) -> None:
        self._tx("INSERT INTO agent_events(run_id,mission_id,seq,ts,kind,state,tool,payload) VALUES(?,?,?,?,?,?,?,?)",
                 (ev.run_id, ev.mission_id, ev.seq, _iso(ev.ts), ev.kind, ev.state, ev.tool,
                  ev.model_dump_json(exclude_none=True)))

    def events(self, mission_id: str | None = None, after_id: int = 0, limit: int = 500) -> list[dict]:
        if mission_id:
            return self._q("SELECT * FROM agent_events WHERE mission_id=? AND id>? ORDER BY id LIMIT ?",
                           (mission_id, after_id, limit))
        return self._q("SELECT * FROM agent_events WHERE id>? ORDER BY id LIMIT ?", (after_id, limit))

    def violations(self, mission_id: str | None = None) -> list[dict]:
        if mission_id:
            return self._q("SELECT * FROM policy_violations WHERE mission_id=? ORDER BY id", (mission_id,))
        return self._q("SELECT * FROM policy_violations ORDER BY id DESC LIMIT 100")

    def close(self) -> None:
        with self._lock:
            self.conn.close()
