"""Emergency stop.

The persisted flag (scheduler_state 'estop') is the source of truth, so a stop
issued from another process (CLI `frostpilot stop`) is honoured: the running
mission polls it. Tripping the switch:
  1. persists the flag (survives restarts; scheduler refuses to start missions),
  2. sets an in-process event that interrupts waits and in-flight LLM calls,
  3. asks the simulator to stop and records whether the stop was CONFIRMED.
Only a human can reset it (`frostpilot reset-estop --confirm` or the dashboard
reset with confirmation). No agent tool can reset it.
"""
from __future__ import annotations

import threading
import time

from frostpilot.schemas import utcnow
from frostpilot.storage.db import Database


class KillSwitch:
    def __init__(self, db: Database):
        self.db = db
        self.event = threading.Event()
        self._sim = None
        self._audit = None
        self._lock = threading.Lock()
        if db.estop_active():
            self.event.set()

    def attach(self, sim=None, auditor=None) -> None:
        self._sim, self._audit = sim, auditor

    def detach(self) -> None:
        self._sim, self._audit = None, None

    def is_tripped(self) -> bool:
        if self.event.is_set():
            return True
        if self.db.estop_active():  # tripped from another process
            self.trip("external stop flag detected", source="persisted-flag")
            return True
        return False

    def trip(self, reason: str, source: str = "operator") -> dict:
        with self._lock:
            t0 = time.perf_counter()
            already = self.event.is_set() and self.db.estop_active()
            self.event.set()
            if not self.db.estop_active():
                self.db.set_kv("estop", {"active": True, "reason": reason, "source": source, "at": utcnow().isoformat()})
            confirmed, detail = None, "no active simulator"
            if self._sim is not None:
                confirmed, detail = self._sim.stop()
            latency_ms = (time.perf_counter() - t0) * 1000
            ack = {"reason": reason, "source": source, "sim_stop_confirmed": confirmed, "sim_detail": detail,
                   "latency_ms": round(latency_ms, 1), "repeat": already}
            self.db.set_kv("estop_ack", ack)
            if self._audit is not None:
                self._audit.log("cancel", explanation=f"EMERGENCY STOP: {reason}",
                                result_summary=detail, duration_ms=latency_ms, cancelled=True)
            return ack

    def reset(self, operator_confirmed: bool) -> bool:
        """Human-only reset. Returns False unless explicitly confirmed."""
        if not operator_confirmed:
            return False
        self.db.set_kv("estop", {"active": False, "reset_at": utcnow().isoformat()})
        self.event.clear()
        return True
