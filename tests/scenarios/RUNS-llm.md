# Scenario runs — policy `llm`

Generated 2026-11-29T07:55:17+00:00 by `scripts/run_all_scenarios.py` (isolated temp DB per run set, local simulator, scenario weather). Model: glm-5.3-flash.

| Scenario | State / outcome | Tool calls | LLM calls | Cost (credits) | Re-plans | Closures met | Arrival failures | Rover readings | Work orders | Policy denials |
|---|---|---|---|---|---|---|---|---|---|---|
| freezing_normal | COMPLETED / completed | 23 | 22 | 0.0081 | 1 | 0 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| blocked_reroute | COMPLETED / completed | 26 | 24 | 0.0099 | 2 | 1 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| blocked_no_alternative | COMPLETED / partial | 20 | 19 | 0.0072 | 2 | 1 | 0 | SEG-0433 wet, SEG-0086 slush | SEG-0086 | 0 |
| low_risk | COMPLETED / no_action_needed | 6 | 3 | 0.0013 | 0 | 0 | 0 | none | none | 0 |
| data_quality | COMPLETED / completed | 21 | 19 | 0.0077 | 1 | 0 | 0 | SEG-0433 wet, SEG-0151 ice, SEG-0493 wet | SEG-0151 | 0 |
| missing_observations | COMPLETED / completed | 24 | 16 | 0.0075 | 1 | 0 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 1 |
| arrival_failure | COMPLETED / completed | 25 | 24 | 0.0089 | 1 | 0 | 1 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 0 |
| weather_outage | COMPLETED / completed | 26 | 17 | 0.0074 | 1 | 0 | 0 | SEG-0433 wet, SEG-0086 slush, SEG-0473 ice | SEG-0473, SEG-0086 | 1 |
| malicious_notice | COMPLETED / completed | 25 | 21 | 0.0086 | 1 | 0 | 0 | SEG-0433 wet, SEG-0151 ice, SEG-0493 snow | SEG-0493, SEG-0151 | 0 |
