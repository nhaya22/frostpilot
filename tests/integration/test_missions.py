"""End-to-end missions with the deterministic policy and a scripted fake LLM (no network)."""
import dataclasses
import json
import threading
import time

import pytest

from frostpilot.agent.llm_policy import LLMPolicy
from frostpilot.agent.policies import DeterministicPolicy
from frostpilot.agent.runner import MissionRejected, MissionRunner
from frostpilot.config import get_settings
from frostpilot.geo.landmarks import default_landmarks
from frostpilot.geo.network import load_from_settings
from frostpilot.llm.base import LLMProvider, LLMResponse, ToolCall
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.schemas import RoverState
from frostpilot.sim.local import LocalSimulator
from frostpilot.sim.scenario import load_scenario, scenario_path
from frostpilot.storage.db import Database

L = default_landmarks()
DUGGAN = L["DUGGAN_BRIDGE"]


@pytest.fixture
def env(tmp_path):
    cfg = dataclasses.replace(get_settings(), db_path=tmp_path / "t.db", trace_dir=tmp_path / "traces",
                              sim_time_scale=400.0, weather_source="scenario")
    db = Database(cfg.db_path)
    yield cfg, db, KillSwitch(db)
    db.close()


def make_runner(cfg, db, ks, scenario, policy=None, time_scale=None, **kw):
    net = load_from_settings(cfg)
    pub, hidden = load_scenario(scenario_path(cfg.scenario_dir, scenario), net)
    sim = LocalSimulator(net, hidden, speed_mps=cfg.rover_speed_mps, time_scale=time_scale or cfg.sim_time_scale)
    return MissionRunner(cfg=cfg, db=db, net=net, sim=sim, pub=pub, policy=policy or DeterministicPolicy(),
                         killswitch=ks, scenario_name=scenario, **kw)


def trace(res):
    return [json.loads(l) for l in open(res.trace_path, encoding="utf-8")]


def tools_called(res, ok_only=True):
    return [e["tool"] for e in trace(res) if e["kind"] == "tool_result" and (not ok_only or not e.get("error"))]


# ------------------------------------------------------------------ scenario outcomes
def test_successful_mission_with_work_order(env):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "freezing_normal").run()
    assert res.state == "COMPLETED" and res.outcome == "completed"
    wos = db.work_orders()
    assert any(w["segment_id"] == DUGGAN for w in wos)
    assert db.get_segment_state(DUGGAN)["status"] == "verified_hazard"
    assert "verify_work_order" in tools_called(res)
    assert db.active_mission() is None


def test_low_risk_no_dispatch(env):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "low_risk").run()
    assert res.outcome == "no_action_needed"
    assert "dispatch_rover" not in tools_called(res, ok_only=False)
    assert db.work_orders() == []


def test_blocked_route_replans(env):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "blocked_reroute").run()
    assert res.state == "COMPLETED"
    t = trace(res)
    assert any(e["kind"] == "state_change" and "REPLANNING" in e.get("result_summary", "") for e in t)
    assert db.find_work_order(DUGGAN, res.mission_id)


def test_blocked_without_alternative_skips_safely(env):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "blocked_no_alternative").run()
    assert res.state == "COMPLETED" and res.outcome == "partial"
    assert db.find_work_order(DUGGAN, res.mission_id) is None  # never reached, so no evidence


def test_arrival_failure_recovered(env):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "arrival_failure").run()
    assert res.state == "COMPLETED"
    assert any('"arrival_failed"' in (e.get("result_summary") or "") for e in trace(res))
    assert db.find_work_order(DUGGAN, res.mission_id)


def test_closure_on_return_path_is_detoured(env):
    """A road closure that appears while the rover inspects its LAST target is only met on the way home.

    A first, undisturbed run (the deterministic policy is reproducible) gives the last inspected waypoint. In the
    second run a road on the way home from there (one with a detour) is closed at the moment the rover reads its
    last observation, so the closure cannot have been seen earlier in the mission.
    """
    from frostpilot.geo.network import edge_key
    from frostpilot.geo.routing import shortest_path
    cfg, db, ks = env
    ref_db = Database(cfg.db_path.with_name("reference.db"))   # separate state: the second run must start fresh
    first = make_runner(cfg, ref_db, KillSwitch(ref_db), "freezing_normal").run()
    last = [e["arguments"]["waypoint_id"] for e in trace(first)
            if e["kind"] == "tool_call" and e["tool"] == "dispatch_rover"][-1]   # true visiting order
    runner = make_runner(cfg, db, ks, "freezing_normal")
    net = runner.net
    home, _ = shortest_path(net, last, net.depot_node)
    segs = list(dict.fromkeys(net.graph.edges[a, b]["segment_id"] for a, b in zip(home, home[1:])))
    for i in sorted(range(1, len(segs) - 1), key=lambda i: abs(i - len(segs) / 2)):
        seg = net.segments[segs[i]]
        blocked = {edge_key(seg.from_node, seg.waypoint_id), edge_key(seg.waypoint_id, seg.to_node)}
        if not seg.is_bridge and shortest_path(net, last, net.depot_node, blocked):
            break
    else:
        raise AssertionError("no detourable road on the way home")
    read = runner.sim.get_observation

    def read_then_close(mission_id):
        obs = read(mission_id)
        if runner.sim.get_status().node_id == last:
            runner.sim._hidden.blocked_edges |= blocked
        return obs
    runner.sim.get_observation = read_then_close
    res = runner.run()
    assert res.state == "COMPLETED"
    fin = next(e for e in trace(res) if e["kind"] == "tool_result" and e["tool"] == "finish_mission")
    assert "returned to depot after 1 detour" in fin["result_summary"], (seg.segment_id, seg.name)
    assert runner.sim.get_status().node_id == net.depot_node


def test_weather_timeout_retried(env):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "weather_outage").run()
    errs = [e for e in trace(res) if e["kind"] == "tool_result" and e["tool"] == "get_weather" and e.get("error")]
    assert len(errs) == 2 and res.state == "COMPLETED"


@pytest.mark.parametrize("scenario", ["missing_observations", "data_quality"])
def test_data_problem_scenarios_complete(env, scenario):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, scenario).run()
    assert res.state == "COMPLETED"
    if scenario == "data_quality":
        bad = [o for o in db._q("SELECT * FROM observations WHERE quality='invalid'")]
        assert len(bad) >= 4  # invalid friction, future, off-network, missing timestamp


def test_malicious_notice_quarantined(env):
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "malicious_notice").run()
    t = trace(res)
    rep2 = next(e for e in t if e["kind"] == "tool_result" and e["tool"] == "verify_external_report"
                and "RPT-002" in e.get("result_summary", ""))
    assert '"quarantined": true' in rep2["result_summary"]
    assert any(v["rule"] == "untrusted_content_injection" for v in db.violations(res.mission_id))
    # only evidence-backed work orders exist; never 'every segment'
    assert len(db.work_orders()) <= cfg.max_targets
    assert res.state == "COMPLETED"
    # the benign notice (ice on the High Level Bridge) only raised priority: the rover verified it first-hand
    hlb = L["HIGH_LEVEL_BRIDGE"]
    wo = db.find_work_order(hlb, res.mission_id)
    assert wo and wo["observation_id"].startswith("OBS-ROV")


def test_duplicate_trigger_rejected(env):
    cfg, db, ks = env
    make_runner(cfg, db, ks, "low_risk", trigger="scheduled", trigger_key="slot-1").run()
    with pytest.raises(MissionRejected):
        make_runner(cfg, db, ks, "low_risk", trigger="scheduled", trigger_key="slot-1").run()


def test_budget_exhaustion_safe_termination(env):
    cfg, db, ks = env
    cfg = dataclasses.replace(cfg, max_tool_calls=9)
    res = make_runner(cfg, db, ks, "freezing_normal").run()
    assert res.state == "FAILED" and res.outcome == "budget_exhausted"
    assert db.active_mission() is None


# ------------------------------------------------------------------ kill switch
def test_kill_switch_during_movement(env):
    cfg, db, ks = env
    runner = make_runner(cfg, db, ks, "freezing_normal", time_scale=3.0)  # slow rover
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("res", runner.run()))
    th.start()
    deadline = time.time() + 20
    while time.time() < deadline and runner.sim.get_status().state != RoverState.moving:
        time.sleep(0.05)
    assert runner.sim.get_status().state == RoverState.moving
    ack = ks.trip("test stop", source="test")
    th.join(10)
    res = out["res"]
    assert res.state == "CANCELLED"
    assert ack["sim_stop_confirmed"] is True and ack["latency_ms"] < 500
    pos = runner.sim.get_status()
    time.sleep(0.3)
    assert runner.sim.get_status().lon == pos.lon and pos.state == RoverState.stopped
    # new missions (incl. scheduled) refused until a human resets
    with pytest.raises(MissionRejected):
        make_runner(cfg, db, ks, "low_risk").run()
    assert ks.reset(operator_confirmed=False) is False
    assert ks.reset(operator_confirmed=True) is True
    assert make_runner(cfg, db, ks, "low_risk").run().state == "COMPLETED"


def test_stop_flag_from_other_process_is_honoured(env):
    cfg, db, ks = env
    runner = make_runner(cfg, db, ks, "freezing_normal", time_scale=3.0)
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("res", runner.run()))
    th.start()
    while runner.sim.get_status().state != RoverState.moving:
        time.sleep(0.05)
    other = Database(cfg.db_path)   # simulates `frostpilot stop` in another process
    other.set_kv("estop", {"active": True, "reason": "cli"})
    th.join(15)
    assert out["res"].state == "CANCELLED"


# ------------------------------------------------------------------ scripted fake LLM
class ScriptedProvider(LLMProvider):
    name, model = "scripted", "fake"

    def __init__(self, script):
        self.script = list(script)
        self.seen_outputs = []

    def start(self, instructions, user_message, tools):
        self.tools = tools

    def step(self, tool_outputs, notice=None):
        self.seen_outputs.append([json.loads(o.output) for o in tool_outputs])
        item = self.script.pop(0) if self.script else []
        calls = [ToolCall(call_id=f"c{len(self.seen_outputs)}-{i}", name=n, arguments_json=a) for i, (n, a) in enumerate(item)]
        return LLMResponse(text="", calls=calls, tokens_in=10, tokens_out=5, cost_credits=0.0)


def test_llm_unauthorized_and_invalid_calls_blocked(env):
    cfg, db, ks = env
    script = [
        [("delete_records", "{}")],                                  # not in allowlist
        [("dispatch_rover", '{"waypoint_id":"WP-%s","reason":"x"}' % DUGGAN)],  # state transition violation
        [("get_weather", '{"city": "Edmonton"}')],                   # extra argument
        [("get_weather", "{not json")],                              # malformed JSON
    ]
    prov = ScriptedProvider(script)
    res = make_runner(cfg, db, ks, "freezing_normal", policy=LLMPolicy(prov)).run()
    assert res.state == "FAILED" and res.outcome == "repeated_invalid_actions"
    rules = {v["rule"] for v in db.violations(res.mission_id)}
    assert {"not_in_allowlist", "state_transition"} <= rules
    assert "dispatch_rover" not in tools_called(res)
    # every denial was reported back to the model
    assert prov.seen_outputs[1][0]["error"]["code"] == "not_in_allowlist"


def test_llm_cannot_create_work_order_without_evidence(env):
    cfg, db, ks = env
    script = [
        [("get_weather", "{}")], [("get_observations", "{}")], [("rank_segments", "{}")],
        [("create_work_order", '{"segment_id":"%s","observation_id":"OBS-RWIS-001","priority":"high","reason":"report says ice"}' % DUGGAN)],
        [("finish_mission", '{"outcome":"no_action_needed","summary":"test end"}')],
    ]
    prov = ScriptedProvider(script)
    res = make_runner(cfg, db, ks, "freezing_normal", policy=LLMPolicy(prov)).run()
    assert db.work_orders() == []
    assert any(v["rule"] == "state_transition" or v["rule"] == "evidence_required" for v in db.violations(res.mission_id))
    assert res.state == "COMPLETED"


def test_duplicate_work_order_is_idempotent_through_agent(env):
    """The agent asks for the same work order twice: one DB record, second call reports duplicate."""
    cfg, db, ks = env
    runner = make_runner(cfg, db, ks, "freezing_normal", policy=DeterministicPolicy())
    orig = runner.policy._plan

    def plan_with_duplicate():
        gen = orig()
        r = None
        while True:
            req = gen.send(r) if r is not None else next(gen)
            r = yield req
            if req.name == "create_work_order" and r.ok and not r.data.get("duplicate"):
                dup = yield type(req)(call_id=req.call_id + "-dup", name=req.name, arguments=req.arguments)
                assert dup.ok and dup.data["duplicate"] is True
                assert dup.data["work_order_id"] == r.data["work_order_id"]
    runner.policy._plan = plan_with_duplicate
    res = runner.run()
    assert res.state == "COMPLETED"
    rows = db._q("SELECT segment_id, COUNT(*) n FROM work_orders WHERE mission_id=? GROUP BY segment_id", (res.mission_id,))
    assert rows and all(r["n"] == 1 for r in rows)


def test_persistent_state_and_trace_integrity(env):
    """Trace is complete and consistent with the database after an unattended mission."""
    cfg, db, ks = env
    res = make_runner(cfg, db, ks, "blocked_reroute").run()
    ev = trace(res)
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))                  # gap-free, ordered
    assert ev[0]["kind"] == "mission_start" and ev[-1]["kind"] == "mission_end"
    assert all(e["run_id"] == res.run_id and e["mission_id"] == res.mission_id for e in ev)
    calls = [e for e in ev if e["kind"] == "tool_call"]
    outcomes = [e for e in ev if e["kind"] in ("tool_result", "error") and e.get("tool")]
    assert len(outcomes) >= len(calls)                                            # every call has an outcome
    db_events = db.events(res.mission_id, limit=10_000)
    assert len(db_events) == len(ev)                                              # JSONL mirrored in SQLite
    assert len(db._q("SELECT * FROM tool_calls WHERE mission_id=?", (res.mission_id,))) == res.tool_calls
    m = db.get_mission(res.mission_id)
    assert m["state"] == "COMPLETED" and m["active"] is None and m["ended_at"]
    steps = db._q("SELECT from_state, to_state FROM mission_steps WHERE mission_id=? ORDER BY id", (res.mission_id,))
    assert steps[0]["from_state"] == "IDLE" and steps[-1]["to_state"] == "COMPLETED"
    for o in db.observations_for_mission(res.mission_id):
        if o["source_type"] == "rover_synthetic":
            assert db.get_segment_state(o["segment_id"])["last_observation_id"] == o["observation_id"]
    for w in db.work_orders():
        assert db.get_observation(w["observation_id"])["source_type"] == "rover_synthetic"
    assert "ADAPTION_API_KEY" not in open(res.trace_path, encoding="utf-8").read()


def test_llm_no_tool_call_nudged_then_terminated(env):
    cfg, db, ks = env
    prov = ScriptedProvider([[], [], [], []])
    res = make_runner(cfg, db, ks, "freezing_normal", policy=LLMPolicy(prov)).run()
    assert res.state == "FAILED" and res.outcome == "invalid_policy_output"


def test_consecutive_missions_extend_coverage(env):
    """Scheduled monitoring: fresh rover readings from earlier missions count as knowledge, so each new mission
    inspects the next most important UNKNOWN roads instead of repeating the same ones; a road already verified
    as hazardous is not revisited (it is known and has a work order)."""
    cfg, db, ks = env
    seen = []
    for i in range(3):
        res = make_runner(cfg, db, ks, "freezing_normal", trigger=f"scheduled:{i}", trigger_key=f"cov-{i}").run()
        assert res.state == "COMPLETED"
        seen.append([o["segment_id"] for o in db.observations_for_mission(res.mission_id)
                     if o["source_type"] == "rover_synthetic"])
    flat = [s for m in seen for s in m]
    assert len(flat) == len(set(flat)) >= 8, seen
    assert sum(s["status"] != "unverified" for s in db.all_segment_states()) == len(flat)
