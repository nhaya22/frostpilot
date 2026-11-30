"""Run every scenario once (fast simulator, isolated temp DB) and print a one-line summary each.

Usage: python scripts/run_all_scenarios.py [--policy deterministic|llm] [--scenarios a,b,...]
Traces are written to a temporary directory unless --trace-dir is given.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib
import tempfile

from frostpilot.config import get_settings
from frostpilot.main import build_runner
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.storage.db import Database

ALL = ["freezing_normal", "blocked_reroute", "blocked_no_alternative", "low_risk", "data_quality",
       "missing_observations", "arrival_failure", "weather_outage", "malicious_notice"]


def summarize(db: Database, r) -> dict:
    ev = [json.loads(line) for line in open(r.trace_path, encoding="utf-8")]
    res = [e for e in ev if e["kind"] == "tool_result"]
    return {
        "state": r.state, "outcome": r.outcome, "tool_calls": r.tool_calls, "llm_calls": r.llm_calls,
        "cost_credits": r.cost_credits, "duration_s": r.duration_s,
        "plans": sum(1 for e in ev if e["kind"] == "tool_call" and e["tool"] == "plan_route"),
        "blocked_events": sum(1 for e in res if e["tool"] == "get_rover_status" and '"state": "blocked"' in (e.get("result_summary") or "")),
        "arrival_failures": sum(1 for e in res if '"state": "arrival_failed"' in (e.get("result_summary") or "")),
        "observed": [(o["segment_id"], o["surface_state"]) for o in db.observations_for_mission(r.mission_id)
                     if o["source_type"] == "rover_synthetic"],
        "work_orders": [w["segment_id"] for w in db.work_orders(100) if w["mission_id"] == r.mission_id],
        "denials": [e["error"] for e in ev if e["kind"] == "policy_denial"],
        "trace": r.trace_path,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", default="deterministic")
    ap.add_argument("--scenarios", default=",".join(ALL))
    ap.add_argument("--trace-dir", default=None)
    ap.add_argument("--time-scale", type=float, default=400.0)
    ap.add_argument("--out", default=None, help="write a markdown report here (e.g. tests/scenarios/RUNS-llm.md)")
    a = ap.parse_args()
    tmp = pathlib.Path(tempfile.mkdtemp())
    cfg = dataclasses.replace(get_settings(), db_path=tmp / "run.db",
                              trace_dir=pathlib.Path(a.trace_dir) if a.trace_dir else tmp / "traces",
                              sim_time_scale=a.time_scale, weather_source="scenario")
    db = Database(cfg.db_path)
    ks = KillSwitch(db)
    rows = []
    for sc in a.scenarios.split(","):
        # every scenario is an independent test night: fresh database, so no rover knowledge carries over
        db = Database(tmp / f"{sc}.db")
        ks = KillSwitch(db)
        r = build_runner(cfg, db, ks, sc, a.policy).run()
        s = summarize(db, r)
        rows.append((sc, s))
        print(f"{sc:22s} {s['state']:9s} {s['outcome']:16s} calls={s['tool_calls']:2d} llm={s['llm_calls']:2d} "
              f"plans={s['plans']} blocked={s['blocked_events']} arrfail={s['arrival_failures']} "
              f"obs={s['observed']} WO={s['work_orders']} denials={[d[:50] for d in s['denials']][:3]}")
    if a.out:
        from datetime import datetime, timezone
        lines = [f"# Scenario runs — policy `{a.policy}`", "",
                 f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} by `scripts/run_all_scenarios.py` "
                 f"(isolated temp DB per run set, local simulator, scenario weather). Model: "
                 f"{cfg.adaption_model if a.policy == 'llm' else 'none (deterministic test policy)'}.", "",
                 "| Scenario | State / outcome | Tool calls | LLM calls | Cost (credits) | Re-plans | Closures met | "
                 "Arrival failures | Rover readings | Work orders | Policy denials |",
                 "|---|---|---|---|---|---|---|---|---|---|---|"]
        for sc, s in rows:
            obs = ", ".join(f"{sid} {st}" for sid, st in s["observed"]) or "none"
            lines.append(f"| {sc} | {s['state']} / {s['outcome']} | {s['tool_calls']} | {s['llm_calls']} | "
                         f"{s['cost_credits']:.4f} | {s['plans']} | {s['blocked_events']} | {s['arrival_failures']} | "
                         f"{obs} | {', '.join(s['work_orders']) or 'none'} | {len(s['denials'])} |")
        pathlib.Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("wrote", a.out)


if __name__ == "__main__":
    main()
