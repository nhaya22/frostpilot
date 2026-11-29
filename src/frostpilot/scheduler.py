"""Mission manager (one active mission, started in a worker thread) and the
interval scheduler that triggers autonomous monitoring runs.

Duplicate-trigger prevention is layered:
  * the scheduler derives a deterministic trigger key per time slot
    ("scheduled:<scenario>:<slot>"), and the missions table has UNIQUE(trigger_key);
  * a partial unique index allows only one active mission;
  * the manager also refuses while its own worker thread is alive.
The scheduler never starts a mission while the emergency stop is active.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from frostpilot.agent.runner import MissionRejected, MissionRunner
from frostpilot.config import Settings
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.schemas import utcnow
from frostpilot.storage.db import Database


class MissionManager:
    def __init__(self, cfg: Settings, db: Database, ks: KillSwitch):
        self.cfg, self.db, self.ks = cfg, db, ks
        self.runner: MissionRunner | None = None
        self.thread: threading.Thread | None = None
        self.last_result = None
        self.last_error: str | None = None
        self._lock = threading.Lock()

    def busy(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, scenario: str, policy: str, weather: str | None = None, trigger: str = "manual",
              trigger_key: str | None = None) -> MissionRunner:
        from frostpilot.main import build_runner
        with self._lock:
            if self.ks.is_tripped():
                raise MissionRejected("emergency stop is active; a human must reset it first")
            if self.busy() or self.db.active_mission():
                raise MissionRejected("a mission is already active")
            if trigger_key and self.db._q("SELECT 1 FROM missions WHERE trigger_key=?", (trigger_key,)):
                raise MissionRejected(f"duplicate trigger {trigger_key}")
            runner = build_runner(self.cfg, self.db, self.ks, scenario, policy, weather, trigger=trigger,
                                  trigger_key=trigger_key)
            self.runner = runner
            started = threading.Event()

            def work():
                started.set()
                try:
                    self.last_result = runner.run()
                    self.last_error = None
                except MissionRejected as e:
                    self.last_error = str(e)
                except Exception as e:  # never let the worker die silently
                    self.last_error = f"{type(e).__name__}: {e}"

            self.thread = threading.Thread(target=work, name=f"mission-{runner.mission_id}", daemon=True)
            self.thread.start()
            started.wait(2)
            return runner


@dataclass
class SchedulerConfig:
    enabled: bool = False
    interval_s: float = 0
    scenario: str = "freezing_normal"
    policy: str = "deterministic"
    weather: str | None = None


@dataclass
class SchedulerStatus:
    enabled: bool
    interval_s: float
    scenario: str
    policy: str
    next_run_at: str | None = None
    last_trigger_key: str | None = None
    last_decision: str = "not started"
    history: list = field(default_factory=list)


class Scheduler:
    def __init__(self, manager: MissionManager, cfg: SchedulerConfig, tick_s: float = 1.0):
        self.m = manager
        self.cfg = cfg
        self.tick_s = tick_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.status = SchedulerStatus(cfg.enabled, cfg.interval_s, cfg.scenario, cfg.policy)
        self._next = 0.0  # first enabled tick runs immediately

    def configure(self, **kw) -> None:
        before = (self.cfg.enabled, self.cfg.scenario, self.cfg.policy)
        for k, v in kw.items():
            if v is not None and hasattr(self.cfg, k):
                setattr(self.cfg, k, v)
        self.status.enabled, self.status.interval_s = self.cfg.enabled, self.cfg.interval_s
        self.status.scenario, self.status.policy = self.cfg.scenario, self.cfg.policy
        if (self.cfg.enabled, self.cfg.scenario, self.cfg.policy) != before:
            self._next = 0.0  # newly enabled or different job: first tick runs immediately
        # changing only the interval keeps the next planned run instead of starting one now
        self.m.db.set_kv("scheduler", self.snapshot())

    def snapshot(self) -> dict:
        s = self.status
        return {"enabled": s.enabled, "interval_s": s.interval_s, "scenario": s.scenario, "policy": s.policy,
                "next_run_at": s.next_run_at, "last_trigger_key": s.last_trigger_key,
                "last_decision": s.last_decision, "history": s.history[-10:]}

    def _note(self, msg: str) -> None:
        self.status.last_decision = msg
        self.status.history.append({"at": utcnow().isoformat(timespec="seconds"), "decision": msg})
        del self.status.history[:-50]       # bounded in memory
        self.m.db.set_kv("scheduler", self.snapshot())

    def tick(self, now: float | None = None) -> str | None:
        """One scheduling decision. Returns the trigger key of a started mission, else None."""
        now = now or time.time()
        if not self.cfg.enabled or self.cfg.interval_s <= 0:
            return None
        if now < self._next:
            return None
        slot = int(now // self.cfg.interval_s)
        key = f"scheduled:{self.cfg.scenario}:{slot}"
        self._next = (slot + 1) * self.cfg.interval_s
        self.status.next_run_at = datetime.fromtimestamp(self._next, timezone.utc).isoformat(timespec="seconds")
        if self.m.ks.is_tripped():
            self._note(f"skipped {key}: emergency stop active")
            return None
        if self.m.busy() or self.m.db.active_mission():
            self._note(f"skipped {key}: mission already active")
            return None
        try:
            r = self.m.start(self.cfg.scenario, self.cfg.policy, self.cfg.weather, trigger="scheduled", trigger_key=key)
        except MissionRejected as e:
            self._note(f"skipped {key}: {e}")
            return None
        self.status.last_trigger_key = key
        self._note(f"started {r.mission_id} for {key}")
        return key

    def _loop(self) -> None:
        while not self._stop.wait(self.tick_s):
            try:
                self.tick()
            except Exception as e:
                self._note(f"scheduler error: {type(e).__name__}: {e}")

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
            self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
