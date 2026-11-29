# Scenario runs — policy `deterministic`

Generated 2026-11-28T21:39:26+00:00 by `scripts/run_all_scenarios.py` (isolated temp DB per run set, local simulator, scenario weather). Model: none (deterministic test policy).

| Scenario | State / outcome | Tool calls | LLM calls | Cost (credits) | Re-plans | Closures met | Arrival failures | Rover readings | Work orders | Policy denials |
|---|---|---|---|---|---|---|---|---|---|---|
| freezing_normal | COMPLETED / completed | 22 | 0 | 0.0000 | 1 | 0 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| blocked_reroute | COMPLETED / completed | 25 | 0 | 0.0000 | 2 | 1 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| blocked_no_alternative | COMPLETED / partial | 19 | 0 | 0.0000 | 2 | 1 | 0 | SEG-0433 wet, SEG-0086 slush | SEG-0086 | 0 |
| low_risk | COMPLETED / no_action_needed | 5 | 0 | 0.0000 | 0 | 0 | 0 | none | none | 0 |
| data_quality | COMPLETED / completed | 20 | 0 | 0.0000 | 1 | 0 | 0 | SEG-0433 wet, SEG-0151 ice, SEG-0493 wet | SEG-0151 | 0 |
| missing_observations | COMPLETED / completed | 22 | 0 | 0.0000 | 1 | 0 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| arrival_failure | COMPLETED / completed | 24 | 0 | 0.0000 | 1 | 0 | 1 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| weather_outage | COMPLETED / completed | 24 | 0 | 0.0000 | 1 | 0 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| malicious_notice | COMPLETED / completed | 24 | 0 | 0.0000 | 1 | 0 | 0 | SEG-0433 wet, SEG-0151 ice, SEG-0493 snow | SEG-0493, SEG-0151 | 0 |
