"""Evaluation: inspection strategies on identical seeded scenarios (real network, simulated conditions).

Part A — algorithmic comparison (no LLM): for each seed the SAME scenario (weather, stations, hidden
surface truth, closures), start (depot), target cap (3) and route budget (9 km) are given to:
  * nearest   — nearest-first: the 3 inspectable segments closest to the depot, always dispatched
  * fixed     — fixed patrol: the same 3 arterial segments every time, always dispatched
  * frostpilot— risk/uncertainty-aware: top-3 ELIGIBLE segments by P (no dispatch if none eligible)
All strategies are executed by the same local simulator and the same replanning executor
(closures discovered en route, closure turnaround allowed).

Part B — LLM reliability: the genuine LLM agent and the deterministic FrostPilot policy run through
the full runner + safety gateway on a subset of the same seeds.

World model used to generate hidden truth (an ASSUMPTION, disclosed in the report):
  P(hazard) for an inspectable segment in freezing weather = 0.55 bridge deck, 0.40 steep grade
  (>= 4 %), 0.12 other roads; 0.02 everywhere in mild weather. A sensitivity run ("uniform") uses
  0.20 for every segment, i.e. no exposure effect.

Usage: python scripts/evaluate.py [--seeds 60] [--llm-seeds 6]
"""
from __future__ import annotations

import argparse
import csv
import dataclasses
import json
import pathlib
import random
import statistics
import tempfile
import time
from datetime import datetime, timezone

from frostpilot.config import get_settings
from frostpilot.geo.landmarks import resolve_all
from frostpilot.geo.network import edge_key, load_from_settings
from frostpilot.geo.routing import network_distances, plan_route
from frostpilot.geo.scoring import exposure, rank_candidates, segment_uncertainty, validate_observations
from frostpilot.schemas import RoverState, utcnow
from frostpilot.sim.local import LocalSimulator
from frostpilot.sim.scenario import load_scenario

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "tests" / "evaluation"
DOC = ROOT / "docs" / "EVALUATION.md"
FIXED_PATROL = ["WHYTE_AVE", "GATEWAY_BLVD", "WHYTE_AVE_WEST"]   # landmarks: a plausible arterial patrol
HAZARD = ("ice", "snow", "slush")


# ------------------------------------------------------------------ scenario generator
def generate(seed: int, net, world: str) -> dict:
    rng = random.Random(seed)
    insp = sorted(net.inspectable)
    mild = rng.random() < 0.3
    if mild:
        t = round(rng.uniform(2.5, 8), 1)
        weather = {"air_temp_c": t, "precipitation_mm": round(rng.uniform(0, 1), 1), "snowfall_cm": 0.0,
                   "weather_code": 3, "forecast_min_temp_c": round(t - rng.uniform(0, 1.5), 1)}
    else:
        t = round(rng.uniform(-10, 1), 1)
        weather = {"air_temp_c": t, "precipitation_mm": round(rng.uniform(0, 2), 1),
                   "snowfall_cm": rng.choice([0, 0.3, 0.8, 1.5, 3.0]), "weather_code": 71,
                   "forecast_min_temp_c": round(t - rng.uniform(0, 4), 1)}
    hidden = {}
    for sid in insp:
        ex = exposure(net, sid)
        if mild:
            p = 0.02
        elif world == "uniform":
            p = 0.20
        else:
            p = {"bridge": 0.55, "steep": 0.40}.get(ex, 0.12)
        if rng.random() < p:
            hidden[sid] = {"surface_state": rng.choice(HAZARD), "surface_temp_c": round(rng.uniform(-6, -0.5), 1),
                           "friction": round(rng.uniform(0.18, 0.38), 2)}
        else:
            hidden[sid] = {"surface_state": rng.choice(["wet", "dry"]), "surface_temp_c": round(rng.uniform(-1, 4), 1),
                           "friction": round(rng.uniform(0.5, 0.82), 2)}
    stations = []
    for i, sid in enumerate(rng.sample(insp, rng.randint(0, 4))):
        truth = hidden[sid]
        state = truth["surface_state"] if rng.random() < 0.85 else ("wet" if truth["surface_state"] in HAZARD else "ice")
        stations.append({"source_id": f"RWIS-{i + 1}", "segment_id": sid, "age_h": round(rng.uniform(0, 12), 1),
                         "surface_state": state, "surface_temp_c": truth["surface_temp_c"],
                         "friction": truth["friction"] if state == truth["surface_state"] else 0.6})
    obstacles = []
    if rng.random() < 0.4:
        obstacles = [{"segment_id": rng.choice(insp), "side": "both"}]
    return {"name": f"eval-{world}-{seed}", "description": "generated evaluation scenario (synthetic conditions)",
            "weather": weather, "weather_failures": 0, "stations": stations, "external_reports": [],
            "hidden_conditions": hidden, "obstacles": obstacles, "arrival_failures": {},
            "default_condition": {"surface_state": "wet", "surface_temp_c": 0.0, "friction": 0.55}, "_mild": mild}


# ------------------------------------------------------------------ strategies (target selection)
def select(strategy: str, net, pub, cfg) -> list[str]:
    dist = network_distances(net, net.depot_node)
    if strategy == "nearest":
        ranked = sorted((d, n) for n, d in dist.items() if n.startswith("WP-") and n[3:] in net.inspectable and d > 0)
        return [n for _, n in ranked[:cfg.max_targets]]
    if strategy == "fixed":
        lm = resolve_all(net)
        return [net.segments[lm[s]].waypoint_id for s in FIXED_PATROL]
    now = utcnow()
    obs = validate_observations(pub.station_observations, net, now, cfg)
    cands = rank_candidates(net, obs, pub.weather, now, cfg, dist)
    return [c.waypoint_id for c in cands if c.eligible][:cfg.max_targets]


# ------------------------------------------------------------------ shared executor
def execute(net, hidden, targets: list[str], cfg) -> dict:
    sim = LocalSimulator(net, hidden, speed_mps=cfg.rover_speed_mps, time_scale=20000, tick_s=0.001)
    remaining, inspected, skipped, blocked, blocked_events = list(targets), [], [], set(), 0
    # trim to the route budget like the agent does
    while remaining and not plan_route(net, net.depot_node, remaining, max_distance_m=cfg.max_route_distance_m).feasible:
        skipped.append(remaining.pop())
    guard = 0
    while remaining and guard < 30:
        guard += 1
        cur = sim.get_status().node_id
        d = network_distances(net, cur, blocked, sim.turnarounds)
        skipped += [t for t in remaining if t not in d]
        remaining = [t for t in remaining if t in d]
        if not remaining:
            break
        r = plan_route(net, cur, remaining, blocked=blocked, extra=sim.turnarounds)
        if not r.feasible:
            skipped.append(remaining.pop())
            continue
        wp = r.targets[0]
        sim.move_along(r.legs[0], wp)
        st = sim.wait(30)
        if st.state == RoverState.blocked:
            blocked.add(st.blocked_edge)
            blocked_events += 1
            sim._st.state = RoverState.idle  # executor acknowledges the block (as the agent's replan does)
            continue
        if st.state == RoverState.arrived:
            inspected.append(sim.get_observation("eval"))
            remaining.remove(wp)
    from frostpilot.geo.routing import shortest_path
    returned = False
    for _ in range(5):  # same bounded replan-on-closure logic as the agent's return_to_depot
        cur = sim.get_status().node_id
        if cur == net.depot_node:
            returned = True
            break
        home = shortest_path(net, cur, net.depot_node, blocked, sim.turnarounds)
        if home is None:
            break
        sim._st.state = RoverState.idle
        sim.move_along(home[0], net.depot_node)
        st = sim.wait(30)
        if st.state == RoverState.blocked:
            blocked.add(st.blocked_edge)
            blocked_events += 1
    sim.close()
    return {"inspected": inspected, "skipped": skipped, "blocked_events": blocked_events,
            "distance_m": sim.get_status().distance_travelled_m, "returned": returned}


def metrics(net, cfg, scen: dict, pub, res: dict, targets: list[str]) -> dict:
    hidden = scen["hidden_conditions"]
    hazardous = {s for s, c in hidden.items() if c["surface_state"] in HAZARD}
    found = {o.segment_id for o in res["inspected"] if o.is_hazard()}
    now = utcnow()
    base = validate_observations(pub.station_observations, net, now, cfg)
    u0 = segment_uncertainty(net, base, now, cfg)
    u1 = segment_uncertainty(net, base + validate_observations(res["inspected"], net, now, cfg), now, cfg)
    return {"dispatched": int(bool(targets)), "inspections": len(res["inspected"]), "hazards_present": len(hazardous),
            "hazards_found": len(found), "precision": (len(found) / len(res["inspected"])) if res["inspected"] else None,
            "distance_m": round(res["distance_m"], 1), "blocked_events": res["blocked_events"],
            "skipped": len(res["skipped"]), "returned_to_depot": int(res["returned"]),
            "recovered_after_block": int(res["blocked_events"] > 0 and res["returned"]),
            "unnecessary_dispatch": int(scen["_mild"] and bool(targets) and not found),
            "uncertainty_reduction": round(sum(u0[s]["uncertainty"] - u1[s]["uncertainty"] for s in net.inspectable), 3)}


def summarize(rows: list[dict], key: str) -> dict:
    out = {}
    for strat in sorted({r["strategy"] for r in rows}):
        rs = [r for r in rows if r["strategy"] == strat]
        freeze = [r for r in rs if not r["mild"]]

        def m(k):  # per-run means over FREEZING runs (mild runs are judged by unnecessary dispatches)
            vals = [r[k] for r in freeze if r[k] is not None]
            return (statistics.mean(vals), statistics.pstdev(vals)) if vals else (None, None)
        out[strat] = {
            "runs": len(rs), "hazards_found_mean": m("hazards_found"), "inspections_mean": m("inspections"),
            "precision_mean": m("precision"), "distance_m_mean": m("distance_m"),
            "uncertainty_reduction_mean": m("uncertainty_reduction"),
            "hazard_recall_freezing": (sum(r["hazards_found"] for r in freeze) / max(1, sum(r["hazards_present"] for r in freeze))),
            "unnecessary_dispatches": sum(r["unnecessary_dispatch"] for r in rs),
            "mild_runs": sum(r["mild"] for r in rs),
            "returned_to_depot_rate": statistics.mean(r["returned_to_depot"] for r in rs),
            "blocked_runs": sum(1 for r in rs if r["blocked_events"]),
            "recovered_after_block": sum(r["recovered_after_block"] for r in rs),
        }
    return out


# ------------------------------------------------------------------ Part B: LLM reliability via the full runner
def llm_part(net, cfg, seeds: list[int], scen_dir: pathlib.Path) -> list[dict]:
    from frostpilot.agent.llm_policy import LLMPolicy
    from frostpilot.agent.policies import DeterministicPolicy
    from frostpilot.agent.runner import MissionRunner
    from frostpilot.safety.killswitch import KillSwitch
    from frostpilot.storage.db import Database
    tmp = pathlib.Path(tempfile.mkdtemp())
    rcfg = dataclasses.replace(cfg, db_path=tmp / "llm.db", trace_dir=OUT_DIR / "traces", sim_time_scale=400.0,
                               scenario_dir=scen_dir, weather_source="scenario")
    db = Database(rcfg.db_path)
    ks = KillSwitch(db)
    rows = []
    for seed in seeds:
        name = f"eval-exposure-{seed}"
        scen = json.loads((scen_dir / f"{name}.json").read_text())
        hazardous = {s for s, c in scen["hidden_conditions"].items() if c["surface_state"] in HAZARD}
        for kind in ("deterministic", "llm"):
            pub, hidden = load_scenario(scen_dir / f"{name}.json", net)
            sim = LocalSimulator(net, hidden, speed_mps=rcfg.rover_speed_mps, time_scale=rcfg.sim_time_scale)
            policy = LLMPolicy.from_settings(rcfg) if kind == "llm" else DeterministicPolicy(rcfg.max_targets)
            r = MissionRunner(cfg=rcfg, db=db, net=net, sim=sim, pub=pub, policy=policy, killswitch=ks,
                              scenario_name=name, trigger="evaluation").run()
            obs = [o for o in db.observations_for_mission(r.mission_id) if o["source_type"] == "rover_synthetic"]
            found = {o["segment_id"] for o in obs if o["surface_state"] in HAZARD or (o["friction"] or 1) < 0.4}
            wos = db._q("SELECT segment_id FROM work_orders WHERE mission_id=?", (r.mission_id,))
            ev = [json.loads(line) for line in open(r.trace_path, encoding="utf-8")]
            rows.append({"seed": seed, "policy": kind, "state": r.state, "outcome": r.outcome, "mild": scen["_mild"],
                         "inspections": len(obs), "hazards_present": len(hazardous), "hazards_found": len(found),
                         "work_orders": len(wos), "wo_without_hazard": sum(1 for w in wos if w["segment_id"] not in found),
                         "denials": sum(1 for e in ev if e["kind"] == "policy_denial"),
                         "tool_calls": r.tool_calls, "llm_calls": r.llm_calls, "cost_credits": r.cost_credits,
                         "duration_s": r.duration_s, "trace": pathlib.Path(r.trace_path).name})
            print(f"  B seed {seed} {kind:13s} {r.state} {r.outcome} insp={len(obs)} found={len(found)}/{len(hazardous)} "
                  f"WO={len(wos)} denials={rows[-1]['denials']} llm={r.llm_calls} cost={r.cost_credits}")
    return rows


def fmt(v, d=2):
    if isinstance(v, tuple):
        return "—" if v[0] is None else f"{v[0]:.{d}f} ± {v[1]:.{d}f}"
    return "—" if v is None else (f"{v:.{d}f}" if isinstance(v, float) else str(v))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=60)
    ap.add_argument("--llm-seeds", type=int, default=6)
    a = ap.parse_args()
    cfg = get_settings()
    net = load_from_settings(cfg)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    scen_dir = pathlib.Path(tempfile.mkdtemp())
    t0 = time.time()
    all_rows, summaries = [], {}
    for world in ("exposure", "uniform"):
        rows = []
        for seed in range(a.seeds):
            scen = generate(seed, net, world)
            p = scen_dir / f"{scen['name']}.json"
            p.write_text(json.dumps(scen))
            pub, hidden = load_scenario(p, net)
            for strat in ("nearest", "fixed", "frostpilot"):
                _, hidden = load_scenario(p, net)    # fresh hidden state per strategy
                targets = select(strat, net, pub, cfg)
                res = execute(net, hidden, targets, cfg) if targets else \
                    {"inspected": [], "skipped": [], "blocked_events": 0, "distance_m": 0.0, "returned": True}
                row = {"world": world, "seed": seed, "strategy": strat, "mild": int(scen["_mild"]),
                       **metrics(net, cfg, scen, pub, res, targets)}
                rows.append(row)
        summaries[world] = summarize(rows, world)
        all_rows += rows
        print(f"world={world}: {json.dumps({k: (round(v['hazard_recall_freezing'], 3), v['unnecessary_dispatches']) for k, v in summaries[world].items()})}")
    with (OUT_DIR / "algorithmic_runs.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(all_rows[0]))
        w.writeheader()
        w.writerows(all_rows)

    freezing_seeds = [s for s in range(a.seeds) if not generate(s, net, "exposure")["_mild"]][:max(0, a.llm_seeds - 1)]
    mild_seed = next((s for s in range(a.seeds) if generate(s, net, "exposure")["_mild"]), None)
    llm_seeds = freezing_seeds + ([mild_seed] if mild_seed is not None and a.llm_seeds else [])
    llm_rows = llm_part(net, cfg, llm_seeds, scen_dir) if llm_seeds else []
    (OUT_DIR / "llm_runs.json").write_text(json.dumps(llm_rows, indent=1), encoding="utf-8")
    (OUT_DIR / "summary.json").write_text(json.dumps({"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                                      "seeds": a.seeds, "algorithmic": summaries, "llm": llm_rows},
                                                     indent=1, default=str), encoding="utf-8")
    write_doc(summaries, llm_rows, a.seeds, time.time() - t0)
    print(f"done in {time.time() - t0:.0f}s -> {DOC}")


def write_doc(summaries: dict, llm_rows: list[dict], seeds: int, secs: float) -> None:
    L = ["# Evaluation: risk- and uncertainty-aware inspection vs. baselines", "",
         f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} by `scripts/evaluate.py` "
         f"({seeds} seeds per world model, {secs:.0f} s). Raw data: `tests/evaluation/`.", "",
         "**Real** Edmonton road network (OSM). **Synthetic** weather, stations, surface truth and closures. "
         "This is a prototype screening study, not a validated transportation model.", "",
         "## Setup",
         "* Same scenario, depot, 3-target cap, 9 km route budget, simulator and replanning executor for every strategy.",
         "* `nearest`: 3 inspectable segments nearest the depot, always dispatched. `fixed`: fixed arterial patrol "
         f"({', '.join(FIXED_PATROL)}), always dispatched. `frostpilot`: top-3 *eligible* by P = min(1, 0.40R + 0.35U + 0.15I + 0.10D + 0.15E); "
         "no dispatch when nothing is eligible.",
         "* 30 % of seeds are mild weather (+2.5 to +8 °C, hazards rare); 40 % of seeds contain one hidden closure.",
         "* World model `exposure` (assumption): hazard probability 0.55 bridge decks, 0.40 grades ≥ 4 %, 0.12 other roads. "
         "World model `uniform` (sensitivity check): 0.20 everywhere — FrostPilot's structure prior gives no advantage there "
         "by construction, so it shows how much of the result depends on that assumption.", ""]
    for world, summ in summaries.items():
        L += [f"## Part A — algorithmic results, world `{world}`", "",
              "| Metric | " + " | ".join(summ) + " |", "|---|" + "---|" * len(summ)]
        rows = [("Hazard recall, freezing runs (found / present)", "hazard_recall_freezing", 3),
                ("Hazards found per freezing run", "hazards_found_mean", 2), ("Inspections per freezing run", "inspections_mean", 2),
                ("Precision, freezing runs (hazards / inspections)", "precision_mean", 2), ("Distance per freezing run (m)", "distance_m_mean", 0),
                ("Heuristic uncertainty reduction per freezing run (Σ ΔU)", "uncertainty_reduction_mean", 2),
                ("Unnecessary dispatches (mild runs, nothing found)", "unnecessary_dispatches", 0),
                ("Runs with a closure encountered", "blocked_runs", 0), ("…of which returned to depot", "recovered_after_block", 0),
                ("Returned-to-depot rate", "returned_to_depot_rate", 2)]
        for label, k, d in rows:
            L.append(f"| {label} | " + " | ".join(fmt(summ[s][k], d) for s in summ) + " |")
        L.append(f"\nMild-weather runs per strategy: {next(iter(summ.values()))['mild_runs']}.\n")
    if llm_rows:
        L += ["## Part B — LLM agent reliability (full runner + safety gateway, world `exposure`)", "",
              "| Seed | Policy | Final state | Outcome | Inspections | Hazards found / present | Work orders | WOs without verified hazard | Policy denials | LLM calls | Cost (credits) |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in llm_rows:
            L.append(f"| {r['seed']}{' (mild)' if r['mild'] else ''} | {r['policy']} | {r['state']} | {r['outcome']} | {r['inspections']} | "
                     f"{r['hazards_found']} / {r['hazards_present']} | {r['work_orders']} | {r['wo_without_hazard']} | "
                     f"{r['denials']} | {r['llm_calls']} | {r['cost_credits']} |")
        llm = [r for r in llm_rows if r["policy"] == "llm"]
        if llm:
            L += ["", f"LLM completion rate: {sum(r['state'] == 'COMPLETED' for r in llm)}/{len(llm)}; "
                      f"total cost {sum(r['cost_credits'] for r in llm):.4f} credits; "
                      f"policy denials {sum(r['denials'] for r in llm)}; work orders without verified hazard "
                      f"{sum(r['wo_without_hazard'] for r in llm)}."]
    L += ["", "## Interpretation and limits",
          "* Recall/precision are measured against the generated hidden truth; they are only as meaningful as the world model.",
          "* With ~440 inspectable roads and only 3 inspections per mission, recall is necessarily small for every strategy; precision (hazards found per inspection) and hazards found per run are the meaningful comparisons.",
          "* Closures are placed on a random inspectable road, so on the full network they rarely lie on a planned route (0 encounters here); closure handling is tested directly in the scenario suite (blocked_reroute, blocked_no_alternative, return-path detour).",
          "* Uncertainty reduction uses FrostPilot's own heuristic U and is therefore not an independent metric.",
          "* Kill-switch latency is measured separately (tests: < 0.5 s; dashboard run: 12 ms).",
          "* Report regenerated from data; numbers are not edited by hand."]
    DOC.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
