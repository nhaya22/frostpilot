"""Append-only audit trail: one JSONL file per run (traces/<run_id>.jsonl) mirrored
into the SQLite agent_events table. Secrets are redacted before anything is written.
No private model chain-of-thought is logged, only tool calls, results and the
short `reason` strings the agent supplies as tool arguments.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable

from frostpilot.schemas import AuditEvent
from frostpilot.storage.db import Database

_SECRET_ENV = ("ADAPTION_API_KEY", "CYBERWAVE_API_KEY", "TREG_API_KEY", "KEENABLE_API_KEY")
_KEYLIKE = re.compile(r"\b(sk|pk|api|key|tok)[-_][A-Za-z0-9_\-]{16,}\b", re.I)


def redact(obj: Any) -> Any:
    secrets = [v for k in _SECRET_ENV if (v := os.getenv(k)) and len(v) >= 8]
    if isinstance(obj, str):
        for s in secrets:
            obj = obj.replace(s, "[REDACTED]")
        return _KEYLIKE.sub("[REDACTED]", obj)
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


class Auditor:
    def __init__(self, db: Database, trace_dir: Path, run_id: str, mission_id: str | None):
        self.db = db
        self.run_id = run_id
        self.mission_id = mission_id
        self.trace_path = Path(trace_dir) / f"{run_id}.jsonl"
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        self._seq = 0
        self._lock = threading.Lock()
        self.listeners: list[Callable[[dict], None]] = []

    def log(self, kind: str, **fields: Any) -> AuditEvent:
        with self._lock:
            self._seq += 1
            fields = {k: redact(v) for k, v in fields.items()}
            ev = AuditEvent(run_id=self.run_id, mission_id=self.mission_id, seq=self._seq, kind=kind, **fields)
            line = ev.model_dump_json(exclude_none=True)
            with self.trace_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
            self.db.log_event(ev)
        for fn in self.listeners:
            try:
                fn(json.loads(line))
            except Exception:
                pass
        return ev
