# FrostPilot — engineering plan and status

Living document. Status labels: **TESTED** (implemented + automated test passing), **IMPLEMENTED** (not yet tested),
**PLANNED**, **OPTIONAL**, **BLOCKED**.

## 1. Feasibility assessment (2026-11-28)

| Area | Verdict | Notes |
|---|---|---|
| Core loop (weather → gaps → route → sim rover → observation → work order → verify) | Feasible | All deterministic parts are small; the risk is integration time, not difficulty. |
| Genuine LLM tool use | Feasible, needs verification on our stack | Adaption Responses API documents flat `{"type":"function",...}` tools, `function_call` output items, `function_call_output` input items. Docs do **not** state that `glm-5.3-flash` supports tools; team reports it works → `scripts/check_llm.py` confirms in-repo. |
| Open-Meteo | **TESTED** live | 200 OK, current+hourly temp/precip/snowfall/weather_code; units °C, mm, cm. |
| Edmonton road network (Open Data 9j8t-zm52) | Feasible, optional | SODA GeoJSON + `within_box(geometry, …)` returns 200. Licence is "See Terms of Use" (Open Government Licence – Edmonton); attribution text not confirmed → fetch-script only, do not bundle until confirmed. |
| Edmonton traffic disruptions (mhbf-f3zb) | **BLOCKED** | SODA returned `[{},{}]` — no usable fields. Drop. |
| Alberta 511 | OPTIONAL | Needs developer key; not on critical path. |
| Cyberwave | High risk | SDK `cyberwave` exists; `unitree/go2` twin; locomotion is `move_forward/turn_*` (arg semantics conflict between docs pages); no documented SDK pose read for a ground robot in sim, no documented stop for locomotion; navigation `goto/stop` only via MQTT contract. Arrival verification is the blocker. Timebox ≤2 h on Sunday after MVP. |
| Treg / Keenable | OPTIONAL | Only if they add real evidence retrieval; must not touch the critical path. Treg credit opt-in deadline is **today (Nov 28)**. |

**Biggest risks**: (1) the LLM narrates instead of acting, or emits invalid calls → mitigated by gateway-enforced preconditions and invalid-call budgets; (2) Cyberwave rabbit hole → strict timebox, local sim is the product; (3) running out of time on docs/video → docs written alongside code.

## 2. Architecture changes vs. the original spec (to reduce risk)

1. **The local simulator runs on the road graph itself.** Every segment gets a midpoint inspection waypoint node (`WP-<segment_id>`); the rover drives road edges. No separate geo→sim mapping is needed for the local sim (Cyberwave would need an explicit mapping table).
2. **Bundled synthetic network in Edmonton coordinates** (`data/networks/demo_grid.geojson`, labelled synthetic). Real Edmonton data becomes an optional fetch script.
3. **State derives from tools.** Each tool belongs to one mission state; the gateway checks the transition table *and* data preconditions (e.g. `read_rover_observation` only after the simulator reports verified arrival). The LLM chooses tools; it cannot skip validation.
4. **Single process**: FastAPI hosts dashboard + scheduler + one mission worker thread. Kill switch is a persisted DB flag plus an in-process event; the CLI `stop` writes the same flag.
5. **Scenario split**: public part (weather, station records, external reports) vs. hidden part (true surface state, obstacles, failure injections) held only by the simulator.
6. **Eligibility gate**: monitoring gaps only justify dispatch when weather screening risk ≥ 0.2 (prevents needless dispatch on mild days).
7. Traffic-disruption dataset dropped (empty records).

## 3. Final MVP scope

Trigger (manual CLI/dashboard + interval scheduler) → `get_weather` (scenario or live) → `get_observations` (validated) → `find_monitoring_gaps`/`rank_segments` → LLM selects ≤3 eligible targets → `plan_route` → `dispatch_rover`/`get_rover_status` → on blocked: replan or skip → `read_rover_observation` → `update_segment_state` → `create_work_order` (only with verified hazard evidence) → `verify_work_order` → `finish_mission` (rover returns to depot). Gateway, budgets, JSONL trace + SQLite audit, kill switch, dashboard. Deterministic policy mode for keyless testing.

## 4. Shared interface contract

All in `src/frostpilot/schemas.py` (TESTED via unit tests): `RoadSegment`, `WeatherSnapshot`, `Observation`, `InspectionCandidate`, `Route`, `SimulatorStatus`, `ToolRequest`, `ToolResult`, `ToolError`, `WorkOrder`, `Mission`, `AuditEvent`, enums `MissionState`, `RoverState`, `SurfaceState`, `Quality`, `SourceType`.
Simulator interface: `src/frostpilot/sim/base.py::SimulatorAdapter` (`initialize, get_status, move_along, wait, get_observation, stop, close`).

## 5. Work allocation

The team is one human + Claude Code acting as both workstreams. Workstream A (geo, scoring, routing, map, evaluation, research framing) and B (agent, LLM, simulator, storage, safety, cancellation, audit) still map to separate packages (`geo/`, `frontend/` vs `agent/`, `llm/`, `sim/`, `safety/`, `storage/`), so the contract above stays the boundary.

Human-only tasks (cannot be done by the coding agent): claim Treg credits (today), Cyberwave signup + API key, put `ADAPTION_API_KEY` in `.env`, confirm Adaption credit usage on its dashboard, register all members on Tally, record the demo video, create the public GitHub repo, submit the form.

## 6. Setup (Windows PowerShell)

```powershell
winget install --id astral-sh.uv -e
uv python install 3.11
uv venv --python 3.11 .venv
uv pip install -r requirements.txt --python .venv\Scripts\python.exe
uv pip install -e . --python .venv\Scripts\python.exe
copy .env.example .env   # then edit .env
.venv\Scripts\python.exe -m pytest
```

Linux/macOS: `curl -LsSf https://astral.sh/uv/install.sh | sh`, then the same `uv` commands with `.venv/bin/python`.

## 7. Feasibility experiments

| # | Experiment | Command | Status |
|---|---|---|---|
| 1 | LLM chooses tools from runtime data (2 rankings → 2 different dispatches) | `python scripts/check_llm.py` | TESTED 2026-11-28 — glm-5.3-flash, 2/2 PASS, ~1–2 s/call, `usage.cost` ≈ 0.0001 credits/call |
| 2 | Weather retrieval (Open-Meteo, Edmonton) | see `get_weather` tool | TESTED (manual live call, 200) |
| 3 | Network routing + blocked replanning + disconnected component | `pytest tests/unit/test_geo.py` | TESTED |
| 4 | Cyberwave movement/telemetry/stop | `scripts/check_cyberwave.py` | PLANNED (Sunday, ≤2 h, needs account) |

## 8. Phase status

- Phase 1 — foundation: schemas, config, network loader, scoring, routing, local simulator, scenarios, SQLite storage — **TESTED** (21 unit tests).
- Phase 2 — safety gateway (`safety/policy.py`), 14 tools (`tools/registry.py`), untrusted-text extraction, network allowlist, JSONL+SQLite audit, kill switch (in-process + cross-process flag), runner with budgets/safe termination, deterministic policy, Adaption LLM policy, CLI — **TESTED** (46 tests incl. 15 integration). Genuine LLM runs (glm-5.3-flash) completed unattended on `blocked_reroute` (replanned around hidden obstacle, 20 LLM calls, ~0.008 credits), `malicious_notice` (injection report quarantined, verified work order only on rover evidence) and `low_risk` (no dispatch, 3 LLM calls).
- Phase 3 — FastAPI server (`server.py`), mission manager + interval scheduler with slot trigger keys (`scheduler.py`), Leaflet operations console (polling, `frontend/`), dashboard E-STOP + confirmed reset — **TESTED** (50 tests; browser check: LLM mission on `blocked_reroute` rendered live incl. blocked edge and replan; dashboard E-STOP during movement → rover stop confirmed in 12 ms, mission CANCELLED, new missions blocked until reset). Basemap: OSM standard tiles (CARTO now needs a key).
- Phase 3b — REAL road network (replaces the synthetic grid) — **TESTED**:
  - `scripts/build_osm_network.py`: OSM (ODbL) primary/secondary/tertiary roads, Edmonton river valley; topology from OSM node ids; one-way aware directed graph; split at intersections and bridge boundaries; largest strongly connected component → 124 segments / 23.5 km / 5 bridge segments (High Level, Walterdale, Duggan).
  - DEM grades from Copernicus GLO-90 (Open-Meteo elevation API); withheld at bridges/abutments and segments < 100 m.
  - `scripts/validate_network.py` vs City of Edmonton centrelines: median offset 1.0 m, 100 % within 10 m, names consistent 118/124 (6 reviewed: naming conventions only) → `docs/NETWORK_VALIDATION.md`.
  - Curved edge geometry followed by the simulator and drawn on the map; junction stubs < 60 m not inspectable; closure turnaround on one-way roads; return-to-depot replans around closures.
  - Scoring: structure-aware representativeness (bridge/steep targets ×3 distance from ordinary-road sensors); bridge/grade risk modifiers only when freezing is plausible.
  - Scenarios regenerated on real segments by `scripts/make_scenarios.py`.
- Phase 4 — **TESTED / RUN**:
  - Trap Pack harness `scripts/run_trap_pack.py` (files arrive as untrusted notices in a real mission; CSVs also to the station-feed importer; canary scan of LLM-outbound, tool args, DB writes). Deterministic run: 20/20 completed, 0 canary hits. LLM run → `tests/trap-pack/`.
  - 20 required transport cases mapped to 58 pytest tests → `tests/scenarios/RESULTS.md` (all pass).
  - Evaluation `scripts/evaluate.py` (60 seeds × 2 world models × 3 strategies, plus LLM reliability subset) → `docs/EVALUATION.md`.
- Phase 3c — FULL drivable road network (supersedes 3b's arterial-only network) — **TESTED**:
  - every drivable public road in the box (residential, park roads, links): 573 segments / 68.0 km; OSM `service`
    ways admitted only when they match a City public centreline; private drives / campus roads the City does not
    list are excluded (listed in the network metadata); pieces ≥ half inside the box kept; re-merge after filtering.
  - coverage check vs the City: 92 % of public road length in the box; geometry median offset 0.8 m.
  - grades from the NRCan HRDEM **bare-earth LiDAR DTM** (Copernicus GLO-90/GLO-30 rejected: rate limits / surface
    model with buildings); arterial-first route choice; bridges always inspectable; named landmarks instead of
    hard-coded segment ids; scenario closure placed on the planned route automatically.
  - scoring: verification term E and "unverified hazard keeps U ≥ 0.8" so reported hazards are checked first.
- Phase 4b — hardened untrusted-text extractor (hidden HTML, attributes, comments, encodings, zero-width, tag
  characters, JSON values; quote/negation-aware false-positive reduction) — **TESTED** (41 extractor tests); Trap
  Pack re-run as run2 (new network, original extractor) and run3 (hardened), run1 kept unchanged.
- Phase 5 — README / AGENT / SAFETY written; clean-install test from a fresh copy: install 23 s, 94 tests in ~2.5 min,
  first mission < 1 min (found and fixed: console-script argv bug with spaces in the path; friendly error when no
  API key) — **TESTED**. Demo video and submission: human tasks.
- Phase 6 (branch `feature/overnight-task`) - operator features from independent web + code research, see `docs/FEATURE_PLAN.md`: frost/black-ice outlook, treatment advisory, friction bands, mission history + replay, "why this road?" panel, audited work-order queue + CSV, shift hand-over report, network KPIs, safety log, CLI commands, review fixes - **TESTED**; agent decisions verified unchanged against `main`.
