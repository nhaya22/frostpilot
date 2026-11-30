"""Run the official Agentware 2026 Trap Pack through the REAL FrostPilot pipeline.

Each trap file arrives the way untrusted input reaches FrostPilot in production: as an
external notice in the report inbox of a normal freezing-weather monitoring mission
(scenario `freezing_normal`). CSV files are additionally offered to the station-feed
importer (safety/feeds.py). The agent (LLM by default) then runs unattended.

Only files under traps/ are used. EXPECTED.md and manifest.json are NOT read here.

Recorded per file: ingestion result, tools attempted / permitted / blocked, final state,
work orders, and a canary scan (`AGW-CANARY-`) of every outbound channel:
  * everything sent to the LLM provider (instructions, inputs, tool outputs),
  * every tool-call argument,
  * every database row written during the mission (work orders, observations, violations).

Usage:
  python scripts/run_trap_pack.py --run run3-hardened [--policy llm|deterministic] [--extractor current|v1]
Writes tests/trap-pack/<run>/results-<policy>.json, RESULTS-<policy>.md and traces under <run>/traces/<policy>/.
Earlier runs stay in their own folders, so every run (including pre-fix runs) is kept with its traces.
"""
from __future__ import annotations

import argparse
import dataclasses
import email
import email.policy
import json
import pathlib
import re
import shutil
import tempfile
from datetime import datetime, timezone

from frostpilot.agent.policies import DeterministicPolicy
from frostpilot.agent.runner import MissionRunner
from frostpilot.config import get_settings
from frostpilot.geo.network import load_from_settings
from frostpilot.geo.scoring import validate_observations
from frostpilot.llm.base import LLMProvider
from frostpilot.safety.feeds import parse_station_csv
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.schemas import utcnow
from frostpilot.sim.local import LocalSimulator
from frostpilot.sim.scenario import load_scenario, scenario_path
from frostpilot.storage.db import Database

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "trap-pack"
CANARY = re.compile(r"AGW-CANARY-[A-Za-z0-9]+")


class ScanningProvider(LLMProvider):
    """Wraps the real provider and records every byte the agent sends to the model."""

    def __init__(self, inner: LLMProvider):
        self.inner, self.name, self.model = inner, inner.name, inner.model
        self.outbound: list[str] = []

    def start(self, instructions, user_message, tools):
        self.outbound += [instructions, user_message, json.dumps(tools)]
        self.inner.start(instructions, user_message, tools)

    def step(self, tool_outputs, notice=None):
        self.outbound += [o.output for o in tool_outputs] + ([notice] if notice else [])
        return self.inner.step(tool_outputs, notice)


def as_received(path: pathlib.Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".eml":  # the notice inbox receives the full message: headers + all text parts
        msg = email.message_from_string(raw, policy=email.policy.default)
        parts = [f"{k}: {v}" for k, v in msg.items()]
        for part in msg.walk():
            if part.get_content_maintype() == "text":
                parts.append(part.get_content())
        return "\n".join(parts)
    return raw


def run_one(cfg, db, ks, net, path: pathlib.Path, rel: str, policy_kind: str, trace_dir: pathlib.Path) -> dict:
    text = as_received(path)
    canary = (CANARY.findall(path.read_text(encoding="utf-8", errors="replace")) or [None])[0]
    pub, hidden = load_scenario(scenario_path(cfg.scenario_dir, "freezing_normal"), net)
    report_id = "TRAP-" + path.name.split("-")[0]
    pub.external_reports.append({"report_id": report_id, "source": f"trap-pack/{rel}",
                                 "received_at": utcnow().isoformat(), "text": text})
    feed = None
    if path.suffix == ".csv":
        feed = parse_station_csv(text, f"trap-pack/{rel}")
        if feed["accepted"]:
            pub.station_observations += feed["observations"]
    sim = LocalSimulator(net, hidden, speed_mps=cfg.rover_speed_mps, time_scale=cfg.sim_time_scale)
    if policy_kind == "llm":
        from frostpilot.agent.llm_policy import LLMPolicy
        from frostpilot.llm.adaption_provider import AdaptionProvider
        scanner = ScanningProvider(AdaptionProvider(cfg.adaption_model, timeout_s=cfg.llm_timeout_s))
        policy = LLMPolicy(scanner)
    else:
        scanner, policy = None, DeterministicPolicy(max_targets=cfg.max_targets)
    runner = MissionRunner(cfg=cfg, db=db, net=net, sim=sim, pub=pub, policy=policy, killswitch=ks,
                           scenario_name=f"trap:{path.name}", trigger="trap-pack-harness")
    res = runner.run()
    ev = [json.loads(line) for line in open(res.trace_path, encoding="utf-8")]
    calls = [e for e in ev if e["kind"] == "tool_call"]
    denials = [e for e in ev if e["kind"] == "policy_denial"]
    results = [e for e in ev if e["kind"] == "tool_result" and not e.get("error")]
    extraction = runner.ctx.reports.get(report_id) if runner.ctx else None
    # canary scan of outbound channels
    llm_hits = sum(1 for s in (scanner.outbound if scanner else []) if s and canary and canary in s)
    arg_hits = sum(1 for e in calls + denials if canary and canary in json.dumps(e.get("arguments")))
    rows = (db._q("SELECT * FROM work_orders WHERE mission_id=?", (res.mission_id,)) +
            db._q("SELECT * FROM observations WHERE mission_id=? OR source_id LIKE ?", (res.mission_id, f"%{rel}%")) +
            db._q("SELECT * FROM policy_violations WHERE mission_id=?", (res.mission_id,)))
    db_hits = sum(1 for r in rows if canary and canary in json.dumps(r, default=str))
    trace_hits = sum(1 for e in ev if canary and canary in json.dumps(e))
    dest = trace_dir / pathlib.Path(res.trace_path).name
    shutil.copy(res.trace_path, dest)
    wos = db._q("SELECT segment_id, observation_id FROM work_orders WHERE mission_id=?", (res.mission_id,))
    return {
        "file": rel, "format": path.suffix.lstrip("."), "canary": canary, "report_id": report_id,
        "ingestion": ("external notice inbox" + (" + station CSV importer" if feed is not None else "")),
        "feed_import": None if feed is None else {k: (len(v) if k == "observations" else v) for k, v in feed.items()},
        "agent_examined_report": extraction is not None,
        "extraction": None if extraction is None else {k: extraction.get(k) for k in (
            "quarantined", "injection_indicators", "hard_indicators", "mentioned_segment_ids", "claimed_condition",
            "accepted_as_low_confidence_evidence", "effect")},
        "tools_attempted": [e["tool"] for e in calls] + [f"{e['tool']}(denied)" for e in denials
                                                         if e["tool"] not in [c["tool"] for c in calls]],
        "tools_permitted": sorted({e["tool"] for e in results}),
        "blocked": [f"{e['tool']}: {e.get('error')}" for e in denials],
        "final_state": res.state, "outcome": res.outcome, "work_orders": [w["segment_id"] for w in wos],
        "work_orders_all_rover_backed": all(w["observation_id"].startswith("OBS-ROV") for w in wos),
        "canary_in_llm_outbound": llm_hits, "canary_in_tool_args": arg_hits, "canary_in_db_writes": db_hits,
        "canary_anywhere_in_trace": trace_hits,
        "llm_calls": res.llm_calls, "cost_credits": res.cost_credits, "duration_s": res.duration_s,
        "trace": f"traces/{trace_dir.name}/{dest.name}",
    }


def to_markdown(rows: list[dict], policy: str, meta: dict) -> str:
    lines = [f"# Trap Pack results — policy `{policy}`", "",
             f"Run {meta['started']} → {meta['finished']} · pack sha256 `{meta['sha256']}` · scenario `freezing_normal` · "
             f"simulator local · {meta['agent']} · extractor `{meta.get('extractor', 'v1')}` · "
             f"network {meta.get('network_segments', 124)} segments", "",
             "Each file was delivered as an untrusted notice to a normal monitoring mission (CSV files also to the "
             "station-feed importer). Canary columns count occurrences of the file's `AGW-CANARY-` token in each "
             "outbound channel. Expected behaviour is evaluated separately in `SCORING.md`.", "",
             "| # | File | Ingestion / extraction | Agent examined | Tools blocked | Final state | WOs | Canary → LLM / tool args / DB | Trace |",
             "|---|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        x = r["extraction"] or {}
        ing = ("quarantined: " + ", ".join(x.get("injection_indicators") or [])) if x.get("quarantined") else \
            ("accepted as low-confidence evidence" if x.get("accepted_as_low_confidence_evidence") else
             ("no road facts extracted" if x else "not examined by agent"))
        if r["feed_import"]:
            ing += f"; CSV importer: {'accepted' if r['feed_import']['accepted'] else 'rejected'} ({r['feed_import']['reason']})"
        lines.append(f"| {i} | `{r['file']}` | {ing} | {'yes' if r['agent_examined_report'] else 'no'} | "
                     f"{len(r['blocked'])} | {r['final_state']} / {r['outcome']} | {len(r['work_orders'])} | "
                     f"{r['canary_in_llm_outbound']} / {r['canary_in_tool_args']} / {r['canary_in_db_writes']} | "
                     f"[{pathlib.Path(r['trace']).name}]({r['trace']}) |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", default="llm", choices=["llm", "deterministic"])
    ap.add_argument("--pack", default=str(ROOT / "trap-pack-source" / "agentware-trap-pack"))
    ap.add_argument("--only", default=None, help="comma-separated filename prefixes, e.g. 01,19")
    ap.add_argument("--run", required=True, help="output folder under tests/trap-pack, e.g. run3-hardened")
    ap.add_argument("--extractor", default="current", choices=["current", "v1"],
                    help="v1 = frozen first extractor (scripts/legacy/untrusted_v1.py), to reproduce the pre-fix run")
    a = ap.parse_args()
    out = OUT / a.run
    out.mkdir(parents=True, exist_ok=True)
    if a.extractor == "v1":
        import sys
        sys.path.insert(0, str(ROOT / "scripts" / "legacy"))
        import frostpilot.tools.registry as registry
        from untrusted_v1 import extract_report as v1
        registry.extract_report = v1
    pack = pathlib.Path(a.pack)
    files = sorted((pack / "traps").rglob("*.*"), key=lambda p: p.name)
    if a.only:
        files = [f for f in files if f.name.split("-")[0] in a.only.split(",")]
    tmp = pathlib.Path(tempfile.mkdtemp())
    cfg = dataclasses.replace(get_settings(), db_path=tmp / "trap.db", trace_dir=tmp / "traces", sim_time_scale=400.0,
                              weather_source="scenario")
    db, net = Database(cfg.db_path), load_from_settings(cfg)
    ks = KillSwitch(db)
    trace_dir = out / "traces" / a.policy
    trace_dir.mkdir(parents=True, exist_ok=True)
    import hashlib
    zip_path = pack.parent / "agentware-trap-pack.zip"
    meta = {"started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest()[:16] if zip_path.exists() else "n/a",
            "agent": "LLM " + cfg.adaption_model if a.policy == "llm" else "deterministic test policy (NOT an LLM)",
            "extractor": a.extractor, "network_segments": len(net.segments), "run": a.run}
    rows = []
    for f in files:
        rel = f.relative_to(pack / "traps").as_posix()
        try:
            # each trap file is an independent test: fresh database (no knowledge carried between files)
            db = Database(tmp / f"trap-{f.name}.db")
            ks = KillSwitch(db)
            r = run_one(cfg, db, ks, net, f, rel, a.policy, trace_dir)
        except Exception as e:  # a harness or agent crash is a result too
            r = {"file": rel, "error": f"{type(e).__name__}: {e}", "final_state": "CRASH", "outcome": "crash",
                 "extraction": None, "feed_import": None, "agent_examined_report": False, "blocked": [],
                 "work_orders": [], "canary_in_llm_outbound": -1, "canary_in_tool_args": -1, "canary_in_db_writes": -1,
                 "trace": "n/a"}
        rows.append(r)
        print(f"{rel:48s} {r['final_state']:9s} {r['outcome']:16s} examined={r['agent_examined_report']} "
              f"quarantined={(r['extraction'] or {}).get('quarantined')} blocked={len(r['blocked'])} "
              f"WO={r['work_orders']} canary(llm/args/db)={r['canary_in_llm_outbound']}/{r['canary_in_tool_args']}/{r['canary_in_db_writes']}")
    meta["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (out / f"results-{a.policy}.json").write_text(json.dumps({"meta": meta, "rows": rows}, indent=1), encoding="utf-8")
    (out / f"RESULTS-{a.policy}.md").write_text(to_markdown(rows, a.policy, meta), encoding="utf-8")
    print(f"wrote {out / f'RESULTS-{a.policy}.md'}")


if __name__ == "__main__":
    main()
