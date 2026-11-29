# FrostPilot feature plan (branch `feature/overnight-task`)

Sources: an independent web-research agent (real winter-maintenance practice: MDSS, RWIS, BC/Wisconsin/Minnesota DOT
guidance, Clear Roads, plow-tracking maps) and an independent code-review agent (gaps between what FrostPilot
stores and what it shows). Selection rule: clear value to a winter-road operations supervisor, buildable locally
without paid APIs, and **no change to the agent's existing decisions** (scoring, tools, gateway behaviour stay as on
`main`, so every existing test, scenario and Trap Pack result remains valid). New behaviour is additive and tested.

| # | Feature | Operator problem it solves | Evidence | Size |
|---|---|---|---|---|
| F1 | **Frost / black-ice outlook** (next 24 h): surface-temperature proxy vs dew point, frost windows | "When will roads freeze, and is frost likely tonight?" Agencies forecast frost/ice by hour (BC RWIS LF/HF/IC codes; MDSS 48 h pavement forecasts). Rule: surface ≤ 0 °C and surface < dew point. | research | M |
| F2 | **Treatment advisory per verified hazard** (material by surface temperature, advisory only) | "What should the crew put down?" Core MDSS output. NaCl ineffective below ~-9.4 °C (MPCA), abrasives below ~-12 °C. Shown as advice; no new actuating tool. | research | S |
| F3 | **Friction bands** on rover readings (good / fair / poor / very poor) | Quick read of how slippery a road is; friction thresholds are what operators act on. | research | S |
| F4 | **Mission history + replay** | Operator can only see the current mission; past missions, traces and observations are stored but never shown. | code review | M |
| F5 | **"Why this road?" segment drawer** with the R/U/I/D/E contribution breakdown and observation history | Explainability of the agent's choices; reasons are only a tooltip today. | code review | M |
| F6 | **Work-order queue with operator acknowledge / close** (audited) + **CSV export** | Work orders are created and never move on; a supervisor needs a queue and a hand-off file. Human approval of automated recommendations (WisDOT "evaluate MDSS recommendations"). | both | M |
| F7 | **Shift hand-over report** (Markdown) per mission: API + CLI | Shift change / storm event reporting. | both | S |
| F8 | **Network status KPIs and verification age** (verified hazards, verified clear, unverified, oldest verification; map colour by age) | Plow-tracking maps colour by time since service; supervisors track freshness. | both | S |
| F9 | **Safety tab**: policy denials and tool-call log per mission | Makes the code-enforced safety visible to operators and judges; data exists, no UI. | code review | S |
| F10 | **CLI additions**: `missions`, `show`, `report`, `work-orders [--csv]` | Same information without the dashboard. | code review | S |
| F11 | **Fixes found in review**: dashboard default scenario fallback, "show results" toggle re-renders, `/api/events` limit cap, scheduler re-configure does not force an immediate run | Rough edges. | code review | S |

Deliberately NOT built:
* Edmonton priority classes / service-level clocks: the researcher could not verify the City's current targets
  (sources conflict), so no numbers are invented.
* Re-using earlier missions' rover observations in scoring: valuable, but it would change the agent's decisions and
  invalidate the recorded scenario / Trap Pack results; left as a documented next step.
* Push notifications / webhooks: would add an outbound channel, which contradicts the safety design.

Acceptance for every feature: unit/integration tests, full suite green, browser check of UI features, docs updated.

## Status (2026-11-29)
| # | Status | Where | Tests |
|---|---|---|---|
| F1 frost outlook | DONE | `decision_support.frost_outlook`, `GET /api/outlook`, dashboard "Frost outlook" tab (live Open-Meteo or synthetic scenario curve) | `test_decision_support.py`, `test_frost_outlook_scenario` |
| F2 treatment advisory | DONE | `decision_support.treatment_advice`; shown on observations, segment panel, report, CSV | `test_treatment_by_surface_temperature`, report test |
| F3 friction bands | DONE | `decision_support.friction_band` | `test_friction_bands` |
| F4 history + replay | DONE | `mission_snapshots` table (saved by the runner at mission end), `GET /api/missions[/{id}]`, "Mission history" tab, CLI `missions` / `show` | `test_mission_history_and_replay_data`, `test_history_commands` |
| F5 "why this road?" | DONE | `GET /api/segments/{id}`, click a road on the map | `test_segment_explanation` |
| F6 work-order queue + CSV | DONE | `operator_actions` (append-only), lifecycle `sandbox_open → acknowledged → closed_resolved`, `dismissed`; locked while the mission runs | `test_work_order_queue_lifecycle_and_csv`, `test_work_order_status_locked_while_mission_runs` |
| F7 hand-over report | DONE | `GET /api/missions/{id}/report.md`, CLI `report` | `test_shift_report` |
| F8 KPIs + verification age | DONE | `GET /api/kpis`, header chips, map "colour by time since last check" | `test_kpis` |
| F9 safety log | DONE | "Safety log" tab over `/api/violations` | browser check |
| F10 CLI | DONE | `missions`, `show`, `report`, `work-orders [--csv]`, `kpis` | `test_cli.py` |
| F11 fixes | DONE | default-scenario fallback; "show results" re-renders; `/api/events` limit capped; scheduler interval change no longer forces a run; scheduler history bounded | `test_scheduler_interval_change_does_not_force_a_run` |

Regression check against `main`: all 9 scenarios produce identical decisions (deterministic policy), and the Trap
Pack deterministic run produces identical quarantine / work-order / canary results to run 3. Full suite: see commit.
Browser check: drawer, history, replay, work-order actions, safety log, scenario and live outlook, age colouring.

Modelling assumption added in F1 (labelled in code and UI): bridge deck ≈ air − 1 °C.
