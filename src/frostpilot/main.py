"""FrostPilot command-line interface.

  frostpilot run --scenario freezing_normal [--policy llm|deterministic] [--weather live|scenario]
  frostpilot stop --reason "..."          # emergency stop (works across processes)
  frostpilot reset-estop --confirm        # human-only reset
  frostpilot status
  frostpilot scenarios
  frostpilot serve [--port 8000]          # dashboard + scheduler
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

from frostpilot.config import Settings, get_settings
from frostpilot.geo.network import load_from_settings
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.sim.local import LocalSimulator
from frostpilot.sim.scenario import load_scenario, scenario_path
from frostpilot.storage.db import Database


def make_policy(kind: str, cfg: Settings):
    if kind == "deterministic":
        from frostpilot.agent.policies import DeterministicPolicy
        return DeterministicPolicy(max_targets=cfg.max_targets)
    if kind in ("llm", "adaption"):
        from frostpilot.agent.llm_policy import LLMPolicy
        return LLMPolicy.from_settings(cfg)
    raise SystemExit(f"unknown policy '{kind}'")


def build_runner(cfg: Settings, db: Database, ks: KillSwitch, scenario: str, policy_kind: str,
                 weather: str | None = None, trigger: str = "manual", trigger_key: str | None = None,
                 listeners=None, sim_holder: dict | None = None):
    from frostpilot.agent.runner import MissionRunner
    net = load_from_settings(cfg)
    pub, hidden = load_scenario(scenario_path(cfg.scenario_dir, scenario), net)
    sim = LocalSimulator(net, hidden, speed_mps=cfg.rover_speed_mps, time_scale=cfg.sim_time_scale)
    if sim_holder is not None:
        sim_holder["sim"], sim_holder["net"] = sim, net
    return MissionRunner(cfg=cfg, db=db, net=net, sim=sim, pub=pub, policy=make_policy(policy_kind, cfg),
                         killswitch=ks, scenario_name=scenario, trigger=trigger, trigger_key=trigger_key,
                         weather_source=weather or cfg.weather_source, listeners=listeners)


def _print_event(ev: dict) -> None:
    kind = ev.get("kind")
    tool = ev.get("tool") or ""
    if kind == "tool_call":
        why = f"  — {ev['explanation']}" if ev.get("explanation") else ""
        print(f"  → {tool}({json.dumps(ev.get('arguments', {}))[:140]}){why}")
    elif kind == "tool_result":
        msg = ev.get("error") or ev.get("result_summary", "")
        print(f"    {'✗' if ev.get('error') else '✓'} {msg[:180]}")
    elif kind == "policy_denial":
        print(f"    ⛔ DENIED {tool}: {ev.get('error')}")
    elif kind == "state_change":
        print(f"  [{ev.get('result_summary')}]")
    elif kind == "llm_call":
        print(f"  · llm {ev.get('duration_ms', 0) or 0:.0f} ms, tokens {ev.get('tokens_in')}/{ev.get('tokens_out')}"
              + (f", error {ev['error']}" if ev.get("error") else ""))
    elif kind in ("mission_start", "mission_end", "cancel", "error", "decision"):
        print(f"  ** {kind}: {ev.get('explanation') or ev.get('error') or ev.get('result_summary') or ''}")


def cmd_run(a, cfg: Settings) -> int:
    from frostpilot.agent.runner import MissionRejected
    db = Database(cfg.db_path)
    ks = KillSwitch(db)
    runner = build_runner(cfg, db, ks, a.scenario, a.policy, a.weather, listeners=[] if a.quiet else [_print_event])
    print(f"FrostPilot mission {runner.mission_id} | scenario={a.scenario} policy={runner.policy.label} "
          f"weather={runner.weather_source} | SIMULATION")
    try:
        res = runner.run()
    except MissionRejected as e:
        print(f"REJECTED: {e}")
        return 2
    print(json.dumps(res.__dict__, indent=1))
    return 0 if res.state == "COMPLETED" else 1


def cmd_stop(a, cfg: Settings) -> int:
    db = Database(cfg.db_path)
    ack = KillSwitch(db).trip(a.reason, source="cli")
    print("EMERGENCY STOP persisted. A running mission in another process will halt on its next check "
          "(simulator stop is confirmed by that process; see its trace).")
    print(json.dumps(ack, indent=1))
    return 0


def cmd_reset(a, cfg: Settings) -> int:
    if not a.confirm:
        print("Refusing: pass --confirm to acknowledge you have reviewed the stop and want to resume.")
        return 2
    KillSwitch(Database(cfg.db_path)).reset(operator_confirmed=True)
    print("Emergency stop cleared by operator.")
    return 0


def cmd_status(a, cfg: Settings) -> int:
    db = Database(cfg.db_path)
    print(json.dumps({"estop": db.get_kv("estop"), "estop_ack": db.get_kv("estop_ack"),
                      "active_mission": db.active_mission(), "recent": db.recent_missions(5),
                      "work_orders": db.work_orders(5)}, indent=1, default=str))
    return 0


def cmd_scenarios(a, cfg: Settings) -> int:
    for p in sorted(cfg.scenario_dir.glob("*.json")):
        d = json.loads(p.read_text())
        print(f"{p.stem:24s} {d.get('description', '')}")
    return 0


def cmd_missions(a, cfg: Settings) -> int:
    from frostpilot import operations as ops
    rows = ops.mission_list(Database(cfg.db_path), a.limit)
    if not rows:
        print("no missions recorded yet")
    for m in rows:
        print(f"{m['mission_id']:12s} {m['started_at'][:19]}  {m['scenario']:22s} {m['state']:9s} "
              f"{(m['outcome'] or ''):16s} WOs={m['work_orders']} denials={m['denials']}")
    return 0


def _latest_mission_id(db: Database, mission_id: str | None) -> str | None:
    if mission_id and mission_id != "latest":
        return mission_id
    rows = db.recent_missions(1)
    return rows[0]["mission_id"] if rows else None


def cmd_show(a, cfg: Settings) -> int:
    from frostpilot import operations as ops
    db = Database(cfg.db_path)
    d = ops.mission_detail(db, _latest_mission_id(db, a.mission_id) or "")
    if d is None:
        print("unknown mission")
        return 2
    m = d["mission"]
    print(f"{m['mission_id']} {m['scenario']} {m['state']}/{m['outcome']} started {m['started_at']}")
    for st in d["steps"]:
        print(f"  {st['ts'][11:19]} {st['from_state']} -> {st['to_state']} ({st['reason']})")
    for o in d["observations"]:
        if o["source_type"] == "rover_synthetic":
            adv = (o.get("treatment_advice") or {}).get("action", "")
            print(f"  rover {o['segment_id']} {o['surface_state']} friction {o['friction']} ({o['friction_band']}) {adv}")
    for w in d["work_orders"]:
        print(f"  WO {w['work_order_id']} {w['segment_id']} {w['priority']} {w['status']}")
    print(f"  tool calls {d['tool_stats']['calls']}, denied {d['tool_stats']['denied']}")
    return 0


def cmd_report(a, cfg: Settings) -> int:
    from frostpilot import operations as ops
    db = Database(cfg.db_path)
    md = ops.mission_report_md(db, load_from_settings(cfg), _latest_mission_id(db, a.mission_id) or "")
    if md is None:
        print("unknown mission")
        return 2
    if a.out:
        pathlib.Path(a.out).write_text(md, encoding="utf-8")
        print(f"wrote {a.out}")
    else:
        print(md)
    return 0


def cmd_work_orders(a, cfg: Settings) -> int:
    from frostpilot import operations as ops
    db = Database(cfg.db_path)
    if a.csv:
        text = ops.work_orders_csv(db, load_from_settings(cfg), a.status)
        if a.out:
            pathlib.Path(a.out).write_text(text, encoding="utf-8")
            print(f"wrote {a.out}")
        else:
            print(text, end="")
        return 0
    for w in db.work_orders(200, status=a.status):
        print(f"{w['work_order_id']}  {w['created_at'][:19]}  {w['segment_id']}  {w['priority']:6s} {w['status']}")
    return 0


def cmd_kpis(a, cfg: Settings) -> int:
    from frostpilot import operations as ops
    print(json.dumps(ops.network_kpis(Database(cfg.db_path), load_from_settings(cfg), cfg), indent=1))
    return 0


def cmd_serve(a, cfg: Settings) -> int:
    import uvicorn
    uvicorn.run("frostpilot.server:app", host=a.host, port=a.port, log_level="warning")
    return 0


def cli(argv=None) -> int:
    cfg = get_settings()
    p = argparse.ArgumentParser(prog="frostpilot")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--scenario", default="freezing_normal")
    r.add_argument("--policy", default=None, help="llm | deterministic (default: LLM_PROVIDER from .env)")
    r.add_argument("--weather", choices=["live", "scenario"], default=None)
    r.add_argument("--quiet", action="store_true")
    s = sub.add_parser("stop")
    s.add_argument("--reason", default="operator emergency stop")
    rs = sub.add_parser("reset-estop")
    rs.add_argument("--confirm", action="store_true")
    sub.add_parser("status")
    sub.add_parser("scenarios")
    ms = sub.add_parser("missions", help="list recent missions")
    ms.add_argument("--limit", type=int, default=20)
    sh = sub.add_parser("show", help="show one mission (default: latest)")
    sh.add_argument("mission_id", nargs="?", default="latest")
    rp = sub.add_parser("report", help="shift hand-over report for a mission (Markdown)")
    rp.add_argument("mission_id", nargs="?", default="latest")
    rp.add_argument("--out", default=None)
    wo = sub.add_parser("work-orders", help="list or export sandbox work orders")
    wo.add_argument("--status", default=None)
    wo.add_argument("--csv", action="store_true")
    wo.add_argument("--out", default=None)
    sub.add_parser("kpis", help="network status KPIs")
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    if argv is None:
        argv = sys.argv[1:]
        # Windows console-script launchers can pass their own path again when the install path contains spaces
        while argv and pathlib.Path(argv[0]).stem.lower() == "frostpilot" and pathlib.Path(argv[0]).suffix:
            argv = argv[1:]
    a = p.parse_args(argv)
    if a.cmd == "run" and a.policy is None:
        a.policy = "llm" if cfg.llm_provider == "adaption" else "deterministic"
    if a.cmd == "run" and a.policy == "llm" and not os.environ.get("ADAPTION_API_KEY"):
        print("ADAPTION_API_KEY is not set (put it in .env), so the LLM agent cannot run.\n"
              "For a keyless run use:  frostpilot run --policy deterministic   (rule-based test policy, not an LLM)",
              file=sys.stderr)
        return 2
    return {"run": cmd_run, "stop": cmd_stop, "reset-estop": cmd_reset, "status": cmd_status,
            "scenarios": cmd_scenarios, "serve": cmd_serve, "missions": cmd_missions, "show": cmd_show,
            "report": cmd_report, "work-orders": cmd_work_orders, "kpis": cmd_kpis}[a.cmd](a, cfg)


if __name__ == "__main__":
    sys.exit(cli())
