# AGENT.md: how FrostPilot decides and acts

FrostPilot is a **bounded tool-using agent**. A language model (Adaption `glm-5.3-flash`) chooses which tool to
call next; Python code decides whether that call is allowed, runs it, and records everything. The model never
touches the simulator, the database or the network directly.

```
trigger (CLI · dashboard · scheduler)
      │
      ▼
MissionRunner ── budgets, kill switch, cancellation, safe termination
      │  asks the policy for the next tool call(s)
      ▼
Policy ── LLMPolicy (Adaption Responses API, function calling)   or   DeterministicPolicy (keyless test policy)
      │  ToolRequest(name, arguments)
      ▼
SafetyGateway ── kill switch → budgets → allowlist → argument schema → state transition → retry limit
      │          → tool preconditions                              (every denial audited + stored)
      ▼
Tool handlers (14) ── geo engine · local rover simulator · SQLite · Open-Meteo (allowlisted host only)
      │
      ▼
Audit trail ── JSONL trace per mission + append-only SQLite tables (missions, steps, tool_calls, observations,
               work_orders, policy_violations, agent_events)
```

## The mission state machine
`IDLE → COLLECTING → VALIDATING → ASSESSING → PLANNING → EXECUTING ⇄ OBSERVING → UPDATING → VERIFYING → COMPLETED`,
with `REPLANNING` after a closure and `CANCELLED` / `FAILED` / `DEGRADED` set only by the runner. Each tool belongs
to one state; the gateway checks the transition table (`safety/policy.py::TRANSITIONS`) before running it, so the
model cannot, for example, file a work order before the rover has observed the road.

## Tools (all in `src/frostpilot/tools/registry.py`)
| Tool | State | What it does | Key preconditions (code-enforced) |
|---|---|---|---|
| `get_weather` | COLLECTING | Scenario weather or live Open-Meteo (allowlisted) | may time out; bounded retries |
| `get_road_state` | COLLECTING | Network summary, rover position, mission limits | — |
| `get_observations` | VALIDATING | Station feed, validated (stale / invalid / future / off-network / conflicting) | — |
| `verify_external_report` | VALIDATING | Deterministic extraction from an UNTRUSTED notice; returns facts + injection indicators, never the raw text | report id must exist |
| `find_monitoring_gaps` | ASSESSING | Segments with high monitoring uncertainty | observations loaded |
| `rank_segments` | ASSESSING | Inspection priority for every segment (formula below) | weather + observations loaded |
| `plan_route` | PLANNING / REPLANNING | Preferred route through ≤ 3 eligible waypoints and back to the depot, avoiding known closures | only eligible waypoints; route ≤ 9 km |
| `dispatch_rover` | EXECUTING | Send the simulated rover to one waypoint of the approved route | waypoint on the approved route |
| `get_rover_status` | EXECUTING | Bounded wait for arrival / closure / arrival failure / stop | — |
| `read_rover_observation` | OBSERVING | Surface reading at the waypoint | **only after verified arrival** |
| `update_segment_state` | UPDATING | Persist the rover observation as the segment's status | observation from this mission |
| `create_work_order` | UPDATING | Sandbox maintenance-review work order | **backed by a hazardous rover observation from this mission**; idempotent per segment |
| `verify_work_order` | VERIFYING | Re-read the saved work order from the DB and check it | — |
| `finish_mission` | COMPLETED | End the mission; rover returns to depot (re-plans around closures met on the way home) | all observations saved; all hazards covered by verified work orders |

There is deliberately **no** tool to close a road, send a message, post or fetch an arbitrary URL, reset the
emergency stop or delete data.

## How targets are chosen
`rank_segments` scores every road segment (`geo/scoring.py`):

`P = min(1, 0.40·R + 0.35·U + 0.15·I + 0.10·D + 0.15·E)`

* **R, weather screening risk:** temperature in the freeze-thaw band, snowfall and precipitation near freezing.
  When freezing is plausible, bridge decks (+0.15) and steep grades ≥ 4 % (+0.10, from the LiDAR terrain model)
  are riskier.
* **U, monitoring uncertainty:** age, distance and quality of the best evidence. A flat-road sensor counts as 3×
  farther away when the target is a bridge or a hill. Conflicting fresh readings, or a hazard reported but not yet
  verified by the rover, keep U ≥ 0.8.
* **I, importance:** arterial 1.0, collector 0.6, local 0.3 (mirrors snow-clearing priorities).
* **D, proximity:** network distance from the rover.
* **E, verification need:** 1 if a fresh, not yet rover-verified hazard report exists for the segment (station or
  notice). Reported hazards are checked first.

A segment is **eligible** only if P ≥ 0.45, R ≥ 0.2 (mild weather never justifies a dispatch), it is reachable,
and it is an inspection target (≥ 60 m, or any bridge deck). The model picks up to 3 eligible targets and writes
its reason into the call; the gateway rejects ineligible ones.

## Routing on real roads
The road graph is **directed**: a one-way street is a single arrow, so neither the planner nor the simulator can
drive against traffic. Route choice prefers arterials (residential streets cost ×1.5, living streets ×3), and all
distances reported are true metres. When the rover meets a hidden closure it stops, the closure is recorded, and
the agent re-plans from the rover's position; on a one-way street it may reverse to the previous intersection.

## The two policies
* **LLMPolicy** (`agent/llm_policy.py`): the genuine agent. The system prompt states the goal, the workflow and
  the safety rules; every tool result is returned as JSON (truncated at 3,500 characters). Malformed tool
  arguments are passed to the gateway, which rejects them, so the model sees the error and corrects itself. The
  model never receives raw untrusted text, secrets or the scenario's hidden truth.
* **DeterministicPolicy** (`agent/policies.py`): a fixed, rule-based sequence used for keyless testing and as the
  algorithmic baseline. It is **not** an LLM and is labelled as such everywhere.

## Budgets and termination (per mission, `config.py`)
| Budget | Limit |
|---|---|
| tool calls | 60 |
| LLM calls | 45 |
| wall time | 600 s |
| Adaption credits | 0.05 |
| targets | 3 |
| route length | 9 km |
| tool failures | 3 per tool+arguments, 8 per tool |

When a budget runs out, or after repeated invalid calls, the runner performs a **safe termination**: the
mission goes to `DEGRADED`, the rover is allowed to settle (if it cannot, the kill switch is tripped), the rover
is returned to the depot by code without consulting the model, and the mission closes as `FAILED` with an explicit
outcome (`budget_exhausted`, `llm_budget_exhausted`, `time_budget_exhausted`, `repeated_invalid_actions`, …).

## Triggers
* CLI: `frostpilot run --scenario freezing_normal --policy llm`
* Dashboard: **Start autonomous run**
* Scheduler: interval monitoring with slot trigger keys (`scheduled:<scenario>:<slot>`). Duplicate triggers are
  rejected by a unique key, and only one mission can be active at a time (partial unique index).

## What the agent does NOT see
Operator features (mission history, "why this road?", work-order lifecycle, treatment advice, frost outlook,
KPIs; see README) live outside the agent loop. They read what the agent recorded, plus a per-mission snapshot the
runner saves when a mission ends. None of them is a tool, and none changes scoring or the gateway.

## Reproducing the agent's results
```
python scripts/run_all_scenarios.py --policy llm --out tests/scenarios/RUNS-llm.md
python scripts/run_trap_pack.py --run run3-hardened --policy llm
python scripts/evaluate.py --seeds 60 --llm-seeds 6
```
