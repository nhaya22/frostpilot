# Evaluation: risk- and uncertainty-aware inspection vs. baselines

Generated 2026-11-29T07:29:22+00:00 by `scripts/evaluate.py` (60 seeds per world model, 898 s). Raw data: `tests/evaluation/`.

**Real** Edmonton road network (OSM). **Synthetic** weather, stations, surface truth and closures. This is a prototype screening study, not a validated transportation model.

## Setup
* Same scenario, depot, 3-target cap, 9 km route budget, simulator and replanning executor for every strategy.
* `nearest`: 3 inspectable segments nearest the depot, always dispatched. `fixed`: fixed arterial patrol (WHYTE_AVE, GATEWAY_BLVD, WHYTE_AVE_WEST), always dispatched. `frostpilot`: top-3 *eligible* by P = min(1, 0.40R + 0.35U + 0.15I + 0.10D + 0.15E); no dispatch when nothing is eligible.
* 30 % of seeds are mild weather (+2.5 to +8 °C, hazards rare); 40 % of seeds contain one hidden closure.
* World model `exposure` (assumption): hazard probability 0.55 bridge decks, 0.40 grades ≥ 4 %, 0.12 other roads. World model `uniform` (sensitivity check): 0.20 everywhere — FrostPilot's structure prior gives no advantage there by construction, so it shows how much of the result depends on that assumption.

## Part A — algorithmic results, world `exposure`

| Metric | fixed | frostpilot | nearest |
|---|---|---|---|
| Hazard recall, freezing runs (found / present) | 0.006 | 0.023 | 0.007 |
| Hazards found per freezing run | 0.37 ± 0.53 | 1.41 ± 0.80 | 0.46 ± 0.59 |
| Inspections per freezing run | 3.00 ± 0.00 | 3.00 ± 0.00 | 3.00 ± 0.00 |
| Precision, freezing runs (hazards / inspections) | 0.12 ± 0.18 | 0.47 ± 0.27 | 0.15 ± 0.20 |
| Distance per freezing run (m) | 2547 ± 0 | 5798 ± 355 | 409 ± 0 |
| Heuristic uncertainty reduction per freezing run (Σ ΔU) | 179.30 ± 41.36 | 46.79 ± 22.05 | 130.91 ± 37.51 |
| Unnecessary dispatches (mild runs, nothing found) | 18 | 5 | 19 |
| Runs with a closure encountered | 0 | 0 | 0 |
| …of which returned to depot | 0 | 0 | 0 |
| Returned-to-depot rate | 1 | 1 | 1 |

Mild-weather runs per strategy: 19.

## Part A — algorithmic results, world `uniform`

| Metric | fixed | frostpilot | nearest |
|---|---|---|---|
| Hazard recall, freezing runs (found / present) | 0.007 | 0.007 | 0.007 |
| Hazards found per freezing run | 0.63 ± 0.69 | 0.59 ± 0.66 | 0.61 ± 0.73 |
| Inspections per freezing run | 3.00 ± 0.00 | 2.98 ± 0.15 | 3.00 ± 0.00 |
| Precision, freezing runs (hazards / inspections) | 0.21 ± 0.23 | 0.20 ± 0.22 | 0.20 ± 0.24 |
| Distance per freezing run (m) | 2547 ± 2 | 5823 ± 1073 | 409 ± 0 |
| Heuristic uncertainty reduction per freezing run (Σ ΔU) | 177.66 ± 38.69 | 52.99 ± 31.44 | 128.67 ± 35.06 |
| Unnecessary dispatches (mild runs, nothing found) | 18 | 5 | 19 |
| Runs with a closure encountered | 1 | 1 | 0 |
| …of which returned to depot | 1 | 0 | 0 |
| Returned-to-depot rate | 1 | 0.98 | 1 |

Mild-weather runs per strategy: 19.

## Part B — LLM agent reliability (full runner + safety gateway, world `exposure`)

| Seed | Policy | Final state | Outcome | Inspections | Hazards found / present | Work orders | WOs without verified hazard | Policy denials | LLM calls | Cost (credits) |
|---|---|---|---|---|---|---|---|---|---|---|
| 0 | deterministic | COMPLETED | completed | 3 | 2 / 66 | 2 | 0 | 0 | 0 | 0.0 |
| 0 | llm | COMPLETED | completed | 3 | 2 / 66 | 2 | 0 | 0 | 20 | 0.008218 |
| 2 | deterministic | COMPLETED | completed | 3 | 1 / 68 | 1 | 0 | 0 | 0 | 0.0 |
| 2 | llm | COMPLETED | completed | 3 | 1 / 68 | 1 | 0 | 0 | 19 | 0.00725 |
| 5 | deterministic | COMPLETED | completed | 3 | 1 / 62 | 1 | 0 | 0 | 0 | 0.0 |
| 5 | llm | COMPLETED | completed | 3 | 1 / 62 | 1 | 0 | 0 | 19 | 0.007187 |
| 6 | deterministic | COMPLETED | completed | 3 | 1 / 77 | 1 | 0 | 0 | 0 | 0.0 |
| 6 | llm | COMPLETED | completed | 3 | 1 / 77 | 1 | 0 | 0 | 19 | 0.007207 |
| 7 | deterministic | COMPLETED | completed | 3 | 2 / 64 | 2 | 0 | 0 | 0 | 0.0 |
| 7 | llm | COMPLETED | completed | 3 | 2 / 64 | 2 | 0 | 0 | 22 | 0.008412 |
| 1 (mild) | deterministic | COMPLETED | no_action_needed | 0 | 0 / 3 | 0 | 0 | 0 | 0 | 0.0 |
| 1 (mild) | llm | COMPLETED | no_action_needed | 0 | 0 / 3 | 0 | 0 | 0 | 3 | 0.001608 |

LLM completion rate: 6/6; total cost 0.0399 credits; policy denials 0; work orders without verified hazard 0.

## Interpretation and limits
* Recall/precision are measured against the generated hidden truth; they are only as meaningful as the world model.
* With ~440 inspectable roads and only 3 inspections per mission, recall is necessarily small for every strategy; precision (hazards found per inspection) and hazards found per run are the meaningful comparisons.
* Closures are placed on a random inspectable road, so on the full network they rarely lie on a planned route (0 encounters here); closure handling is tested directly in the scenario suite (blocked_reroute, blocked_no_alternative, return-path detour).
* Uncertainty reduction uses FrostPilot's own heuristic U and is therefore not an independent metric.
* Kill-switch latency is measured separately (tests: < 0.5 s; dashboard run: 12 ms).
* Report regenerated from data; numbers are not edited by hand.
