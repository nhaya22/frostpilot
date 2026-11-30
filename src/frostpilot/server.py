"""FastAPI monitoring server: dashboard, live state, mission trigger, scheduler and emergency stop.

Run:  frostpilot serve   (http://127.0.0.1:8000)
The dashboard is a monitoring console, not a chatbot. It can start a mission
(single event trigger), configure the scheduler, trip the emergency stop and,
with explicit confirmation, reset it.
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from frostpilot.agent.runner import MissionRejected
from frostpilot.config import get_settings
from frostpilot.geo.network import load_from_settings
from frostpilot.safety.killswitch import KillSwitch
from frostpilot.scheduler import MissionManager, Scheduler, SchedulerConfig
from frostpilot import operations as ops
from frostpilot.storage.db import WORK_ORDER_TRANSITIONS, Database

FRONTEND = Path(__file__).parent / "frontend"
cfg = get_settings()
db = Database(cfg.db_path)
ks = KillSwitch(db)
manager = MissionManager(cfg, db, ks)
net = load_from_settings(cfg)
default_policy = "llm" if cfg.llm_provider == "adaption" else "deterministic"
scheduler = Scheduler(manager, SchedulerConfig(enabled=float(os.getenv("SCHEDULER_INTERVAL_S", "0")) > 0,
                                               interval_s=float(os.getenv("SCHEDULER_INTERVAL_S", "0")),
                                               policy=default_policy))


@asynccontextmanager
async def lifespan(app: FastAPI):
    n = db.abandon_stale_active("server restart: mission left active by a previous process")
    if n:
        print(f"marked {n} stale active mission(s) as FAILED")
    scheduler.start()
    yield
    scheduler.shutdown()
    if manager.busy():
        ks.trip("server shutdown", source="server")


app = FastAPI(title="FrostPilot", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


def _ll(node: str) -> list[float]:
    lon, lat = net.node_lonlat(node)
    return [round(lat, 6), round(lon, 6)]


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/api/network")
def network():
    return {"geojson": net.to_geojson(), "depot": _ll(net.depot_node), "is_synthetic": net.is_synthetic,
            "source": net.source, "attribution": net.metadata.get("attribution"),
            "osm_base_timestamp": net.metadata.get("osm_base_timestamp"),
            "waypoints": {w: _ll(w) for w in net.waypoints()},
            "excluded": _excluded_layer()}


def _excluded_layer() -> dict | None:
    """OSM road pieces deliberately left out of the operational network (drawn greyed out, never routed)."""
    name = net.metadata.get("excluded_layer")
    p = cfg.network_path.parent / name if name else None
    return json.loads(p.read_text(encoding="utf-8")) if p and p.exists() else None


@app.get("/api/scenarios")
def scenarios():
    return [{"name": p.stem, "description": json.loads(p.read_text()).get("description", "")}
            for p in sorted(cfg.scenario_dir.glob("*.json"))]


@app.get("/api/state")
def state():
    r = manager.runner
    out = {
        "modes": {"default_policy": default_policy, "llm_model": cfg.adaption_model if default_policy == "llm" else None,
                  "simulator": cfg.simulator, "weather_default": cfg.weather_source,
                  "network": "synthetic" if net.is_synthetic else "real", "road_data": "SIMULATED"},
        "estop": db.get_kv("estop", {"active": False}), "estop_ack": db.get_kv("estop_ack"),
        "scheduler": scheduler.snapshot(),
        "busy": manager.busy(), "last_error": manager.last_error,
        "segment_states": {s["segment_id"]: s for s in db.all_segment_states()},
        "work_orders": db.work_orders(20),
        "recent_missions": db.recent_missions(8),
        "mission": None,
    }
    if r is None:
        return out
    ctx = r.ctx
    m = db.get_mission(r.mission_id)
    st = r.sim.get_status()
    mission = {
        "mission_id": r.mission_id, "run_id": r.run_id, "scenario": r.scenario_name, "policy": r.policy.label,
        "is_llm": r.policy.is_llm, "trigger": r.trigger, "weather_source": r.weather_source,
        "db": m, "state": ctx.state.value if ctx else "IDLE", "running": not r.done,
        "current_decision": r.current_decision,
        "rover": {"state": st.state.value, "node": st.node_id, "latlng": [round(st.lat, 6), round(st.lon, 6)],
                  "target": st.target_waypoint, "distance_m": round(st.distance_travelled_m, 1),
                  "last_event": st.last_event, "path": net.path_latlng(st.path_taken, getattr(r.sim, "turnarounds", None))},
        "budget": {"tool_calls": ctx.tool_calls if ctx else 0, "max_tool_calls": cfg.max_tool_calls,
                   "llm_calls": r.llm_calls, "max_llm_calls": cfg.max_llm_calls,
                   "cost_credits": round(r.cost, 6), "max_cost_credits": cfg.max_cost_credits,
                   "max_seconds": cfg.max_mission_seconds},
    }
    if ctx:
        w = ctx.weather
        mission.update({
            "weather": w.model_dump(mode="json") if w else None,
            "candidates": [c.model_dump() for c in ctx.candidates[:10]],
            "route": None if not ctx.route else {"targets": ctx.route.targets,
                                                 "path": net.path_latlng(ctx.route.node_path, getattr(r.sim, "turnarounds", None)),
                                                 "distance_m": ctx.route.total_distance_m},
            "targets_latlng": {t: _ll(t) for t in (ctx.route.targets if ctx.route else [])},
            "blocked_edges": [_edge_latlng(e) for e in sorted(ctx.blocked_edges)],
            "inspected": sorted(ctx.inspected),
            "observations": [ops._enrich_observation(o.model_dump(mode="json")) for o in ctx.mission_obs.values()],
            "data_quality": _quality_summary(ctx),
            "reports": list(ctx.reports.values()),
            "work_orders": [wo.model_dump(mode="json") | {"verified": k in ctx.verified_work_orders}
                            for k, wo in ctx.work_orders.items()],
        })
    out["mission"] = mission
    return out


def _edge_latlng(key: str) -> list[list[float]]:
    a, b = key.split("|")
    return net.path_latlng([a, b] if net.graph.has_edge(a, b) else [b, a])


def _quality_summary(ctx) -> dict:
    q: dict[str, int] = {}
    flagged = []
    for o in ctx.observations:
        if o.source_type.value == "rover_synthetic":
            continue
        q[o.quality.value] = q.get(o.quality.value, 0) + 1
        if o.quality_flags:
            flagged.append({"id": o.observation_id, "source": o.source_id, "quality": o.quality.value,
                            "flags": o.quality_flags})
    return {"counts": q, "flagged": flagged[:12]}


@app.get("/api/events")
def events(after: int = 0, mission_id: str | None = None, limit: int = 200):
    rows = db.events(mission_id, after_id=after, limit=max(1, min(limit, 1000)))
    return [{"id": r["id"], **json.loads(r["payload"])} for r in rows]


@app.get("/api/violations")
def violations(mission_id: str | None = None):
    return db.violations(mission_id)


class StartReq(BaseModel):
    scenario: str = Field(default="freezing_normal", pattern=r"^[a-z0-9_]{1,40}$")
    policy: str = Field(default=default_policy, pattern=r"^(llm|deterministic)$")
    weather: str | None = Field(default=None, pattern=r"^(live|scenario)$")


@app.post("/api/missions")
def start_mission(req: StartReq):
    if not (cfg.scenario_dir / f"{req.scenario}.json").exists():
        raise HTTPException(404, "unknown scenario")
    try:
        r = manager.start(req.scenario, req.policy, req.weather, trigger="event:dashboard")
    except MissionRejected as e:
        raise HTTPException(409, str(e))
    except RuntimeError as e:   # e.g. missing API key
        raise HTTPException(400, str(e))
    return {"mission_id": r.mission_id, "run_id": r.run_id}


class StopReq(BaseModel):
    reason: str = Field(default="dashboard emergency stop", max_length=200)


@app.post("/api/estop")
def estop(req: StopReq):
    return ks.trip(req.reason, source="dashboard")


class ResetReq(BaseModel):
    confirm: bool = False
    note: str = Field(default="", max_length=200)


@app.post("/api/estop/reset")
def estop_reset(req: ResetReq):
    if manager.busy():
        raise HTTPException(409, "mission worker still winding down; retry in a moment")
    if not ks.reset(operator_confirmed=req.confirm):
        raise HTTPException(400, "reset requires explicit confirmation")
    return {"reset": True}


class SchedReq(BaseModel):
    enabled: bool
    interval_s: float = Field(ge=0, le=86400)
    scenario: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,40}$")
    policy: str | None = Field(default=None, pattern=r"^(llm|deterministic)$")


@app.post("/api/scheduler")
def configure_scheduler(req: SchedReq):
    if req.enabled and req.interval_s < 30:
        raise HTTPException(400, "interval must be at least 30 s")
    scheduler.configure(enabled=req.enabled, interval_s=req.interval_s, scenario=req.scenario, policy=req.policy)
    return scheduler.snapshot()


# ------------------------------------------------------------------ operator views (read-only except work-order status)
@app.get("/api/missions")
def missions(limit: int = 30):
    return ops.mission_list(db, max(1, min(limit, 200)))


@app.get("/api/missions/{mission_id}")
def mission_detail(mission_id: str):
    d = ops.mission_detail(db, mission_id)
    if d is None:
        raise HTTPException(404, "unknown mission")
    return d


@app.get("/api/missions/{mission_id}/report.md", response_class=PlainTextResponse)
def mission_report(mission_id: str):
    md = ops.mission_report_md(db, net, mission_id)
    if md is None:
        raise HTTPException(404, "unknown mission")
    return PlainTextResponse(md, media_type="text/markdown",
                             headers={"Content-Disposition": f'attachment; filename="frostpilot-{mission_id}.md"'})


@app.get("/api/segments/{segment_id}")
def segment(segment_id: str):
    d = ops.segment_detail(db, net, cfg, segment_id)
    if d is None:
        raise HTTPException(404, "unknown segment")
    return d


@app.get("/api/kpis")
def kpis():
    return ops.network_kpis(db, net, cfg)


@app.get("/api/work_orders")
def work_orders(status: str | None = None, limit: int = 100):
    return db.work_orders(max(1, min(limit, 1000)), status=status)


@app.get("/api/work_orders.csv", response_class=PlainTextResponse)
def work_orders_csv(status: str | None = None):
    return PlainTextResponse(ops.work_orders_csv(db, net, status), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="frostpilot-work-orders.csv"'})


class WorkOrderStatusReq(BaseModel):
    status: str = Field(pattern=r"^(acknowledged|closed_resolved|dismissed)$")
    note: str = Field(default="", max_length=300)
    operator: str = Field(default="operator", pattern=r"^[A-Za-z0-9 ._-]{1,40}$")


@app.post("/api/work_orders/{work_order_id}/status")
def set_work_order_status(work_order_id: str, req: WorkOrderStatusReq):
    """Operator lifecycle for sandbox work orders (human action, audited in operator_actions)."""
    try:
        return db.set_work_order_status(work_order_id, req.status, req.operator, req.note)
    except KeyError:
        raise HTTPException(404, "unknown work order")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/work_orders/transitions")
def work_order_transitions():
    return {k: sorted(v) for k, v in WORK_ORDER_TRANSITIONS.items()}


@app.get("/api/outlook")
def frost_outlook(source: str = "scenario", scenario: str = "freezing_normal"):
    """Frost / black-ice outlook (advisory). 'live' uses Open-Meteo (allowlisted); 'scenario' builds a synthetic
    24 h curve from the scenario's weather."""
    if source == "live":
        try:
            return ops.outlook(ops.live_outlook_hours(cfg), "Open-Meteo hourly forecast (real)")
        except Exception as e:
            raise HTTPException(502, f"live weather unavailable: {type(e).__name__}")
    p = cfg.scenario_dir / f"{scenario}.json"
    if not p.exists() or not scenario.replace("_", "").isalnum():
        raise HTTPException(404, "unknown scenario")
    w = json.loads(p.read_text())["weather"]
    return ops.outlook(ops.synthetic_outlook(w), f"scenario {scenario} (synthetic curve)")
