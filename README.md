# FrostPilot

**An autonomous winter-road inspection agent for Edmonton.** FrostPilot watches the weather and the road-sensor
feed, works out which roads are both risky and poorly monitored, sends a (simulated) inspection rover to look,
re-routes around closures, and files sandbox maintenance work orders only where the rover actually found ice,
snow or slush.

Agentware 2026 · Open Track · MIT licence.

| | |
|---|---|
| **Real** | Edmonton road network: every drivable public road in the river-valley study area (OpenStreetMap, cross-checked against City of Edmonton centrelines), one-way rules, bridges, LiDAR terrain grades, live weather (optional) |
| **Simulated / synthetic** | the rover, road-surface readings, road-weather station records, closures and failures in the test scenarios |
| **The agent** | a genuine LLM (Adaption `glm-5.3-flash`) choosing tools, with every call checked by a code-enforced safety gateway |

## Quick start (about 5 minutes)

Requirements: Python 3.11 and [uv](https://docs.astral.sh/uv/) (or plain `pip`).

```powershell
git clone <this repo> frostpilot
cd frostpilot
uv venv --python 3.11 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
copy .env.example .env
```
On Linux or macOS use `.venv/bin/python` and `cp`.

**Keyless run** (rule-based test policy, no account needed):
```powershell
.venv\Scripts\frostpilot.exe run --scenario blocked_reroute --policy deterministic
```

**Genuine LLM agent:** put your key in `.env` (`ADAPTION_API_KEY=...`), then:
```powershell
.venv\Scripts\python.exe scripts\check_llm.py           # verifies the key and tool calling
.venv\Scripts\frostpilot.exe run --scenario malicious_notice
```

**Dashboard** (map, live audit stream, emergency stop):
```powershell
.venv\Scripts\frostpilot.exe serve        # then open http://127.0.0.1:8000
```

**Tests:**
```powershell
.venv\Scripts\python.exe -m pytest
```
From a clean copy: install 23 s, all tests 143 s, first mission under a minute.

**New to the project?** Read [docs/PRESENTING.md](docs/PRESENTING.md): a plain-language explanation, a
screen guide and a 3-minute demo script.

## What happens in a mission
1. **Trigger:** CLI, dashboard button, or the interval scheduler.
2. **Collect:** weather (scenario or live Open-Meteo), road-weather station records, untrusted public notices.
3. **Validate:** stale, future-dated, broken, off-network and contradictory sensor records are flagged. Notices are
   reduced to facts by deterministic code and quarantined if they contain instructions; the raw text never
   reaches the model.
4. **Assess:** every road segment gets an inspection priority from weather risk (bridges and steep grades freeze
   first), monitoring uncertainty, road importance, proximity, and whether a hazard was reported but not yet
   verified (see [AGENT.md](AGENT.md)).
5. **Plan and drive:** up to 3 targets, arterial-first routes that obey one-way streets. Hidden closures are found
   en route, and the agent re-plans.
6. **Observe and act:** the rover reads the surface. A work order is created only for a hazard the rover verified,
   then re-read from the database to check it.
7. **Finish:** the rover returns to the depot (re-routing around closures met on the way home) and the mission is
   closed with a full trace.

The dashboard's bottom panel, the **Live audit stream**, shows each of these steps as it happens: the model's
choice, the safety gateway's verdict and the tool's result.

## Operator tools (dashboard, API and CLI)
These help the human supervisor; none of them is available to the agent, and none changes the agent's decisions.
* **Why this road?** Click any road on the map to see its score broken into weather risk, uncertainty, importance,
  proximity and "unverified hazard report", its rank among all roads, the reasons, the rover's readings and its work
  orders (`GET /api/segments/{id}`).
* **Mission history and replay:** every mission is listed; replay draws its planned route, the rover's actual path
  and the readings on the map, and shows that mission's audit stream (`frostpilot missions`, `frostpilot show`).
* **Work-order queue:** acknowledge, close or dismiss sandbox work orders. Each action is recorded in an
  append-only operator log, and orders stay locked while the mission that created them is running. Export as CSV
  (`frostpilot work-orders --csv`).
* **Shift hand-over report** per mission (Markdown): roads inspected, readings, treatment advice, work orders,
  open items, safety denials (`frostpilot report latest`).
* **Treatment advice and friction bands** on every verified hazard, for example "plow first; apply salt (NaCl),
  pre-wetted", or abrasives below about −12 °C. Constants are sourced in `src/frostpilot/decision_support.py`.
  This is advisory screening guidance only.
* **Frost / black-ice outlook (24 h):** the estimated road and bridge-deck surface temperature against the dew point,
  with frost and ice windows shaded. It uses live Open-Meteo data or a synthetic curve for scenarios.
* **Network status:** header counts of verified hazards, verified clear and unverified roads, and open work orders.
  The map can colour roads by time since the rover last checked them (`frostpilot kpis`).
* **Safety log:** every refusal by the gateway or the notice extractor.

## Safety in one paragraph
The model can only call 14 narrow tools, and every call passes a gateway that checks the emergency stop, budgets,
the tool allowlist, argument schemas, the mission state machine and tool preconditions. There is no tool to
contact anyone, fetch a URL, close a road or reset the stop. The emergency stop (dashboard, CLI or API) halts the
rover within one simulator tick and blocks new missions until an operator confirms a reset. Every step is written
to an append-only SQLite trail and a JSONL trace. Details: [SAFETY.md](SAFETY.md).

## Results
* **20 required transportation test cases:** all pass, each mapped to the tests that prove it
  ([tests/scenarios/RESULTS.md](tests/scenarios/RESULTS.md)).
* **9 scenarios with the LLM agent:** [tests/scenarios/RUNS-llm.md](tests/scenarios/RUNS-llm.md); deterministic
  policy: [RUNS-deterministic.md](tests/scenarios/RUNS-deterministic.md).
* **Trap Pack** (adversarial files): [tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md). Every run is kept,
  including the first, pre-fix run with its traces.
* **Baseline comparison** (60 seeded scenarios, FrostPilot vs fixed patrol vs nearest-first):
  [docs/EVALUATION.md](docs/EVALUATION.md).
* **Road network validation** against the City of Edmonton: [docs/NETWORK_VALIDATION.md](docs/NETWORK_VALIDATION.md).

## Repository layout
```
src/frostpilot/
  agent/      runner (budgets, termination), LLM policy, deterministic policy
  llm/        provider-independent adapter + Adaption provider
  safety/     gateway, kill switch, audit, untrusted-text extraction, network allowlist, feed importer
  tools/      the 14 tools and their schemas
  geo/        road network, routing, scoring, named landmarks
  sim/        local rover simulator, scenario loader
  storage/    SQLite (append-only audit tables)
  frontend/   Leaflet dashboard
  server.py   FastAPI + scheduler
data/         road network, scenarios, SOURCES.md (provenance and licences)
scripts/      network build/validation, scenario generator, evaluation, Trap Pack harness
tests/        unit, integration, scenario reports, Trap Pack results, evaluation data
docs/         evaluation, network validation, engineering plan
```

## Configuration (`.env`)
| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `adaption` | `adaption` (LLM agent) or `deterministic` (keyless test policy) |
| `ADAPTION_API_KEY` | — | never commit it; `.env` is gitignored |
| `ADAPTION_MODEL` | `glm-5.3-flash` | |
| `WEATHER_SOURCE` | `scenario` | `scenario` (synthetic) or `live` (Open-Meteo, no key) |
| `SIM_TIME_SCALE` | `20` | simulator speed-up |
| `FROSTPILOT_DB` / `FROSTPILOT_TRACE_DIR` | `runtime/frostpilot.db` / `traces` | state and traces |
| `SCHEDULER_INTERVAL_S` | `0` | autonomous monitoring interval (0 = off) |

## Data and licences
Road data © OpenStreetMap contributors (ODbL). Terrain: Natural Resources Canada HRDEM LiDAR (Open Government
Licence – Canada). Validation data: City of Edmonton Open Data. Weather: Open-Meteo (CC BY 4.0). Trap Pack:
Hackathon Raptors (CC BY 4.0). See [data/SOURCES.md](data/SOURCES.md). Code: MIT ([LICENSE](LICENSE)).

## Limitations
The rover and every surface condition are simulated, so FrostPilot makes **no claim about real road conditions**.
The priority formula is a screening heuristic, and its advantage in the evaluation depends on the assumption that
bridges and steep grades ice more often. The notice-injection detector is rule-based: it contains all tested
attacks but does not flag every one.
