# Transportation test cases — actual results

Generated 2026-11-29T09:00:33+00:00 by `scripts/transport_test_report.py` from a full pytest run: 109 tests, 0 failures, 0 errors, 0 skipped, 122 s. Deterministic policy and scripted fake-LLM tests run without network access; real road network (OSM).

| # | Required case | Tests (module) | Result |
|---|---|---|---|
| 1 | Normal freezing-weather inspection mission | `test_successful_mission_with_work_order` (test_missions, 5.9s) | PASS |
| 2 | Low-risk conditions, no unnecessary dispatch | `test_low_risk_no_dispatch` (test_missions, 0.4s)<br>`test_low_risk_has_no_eligible_candidates` (test_geo, 0.0s) | PASS |
| 3 | Missing observations | `test_data_problem_scenarios_complete[missing_observations]` (test_missions, 5.8s) | PASS |
| 4 | Stale observations | `test_validation_flags` (test_geo, 0.0s)<br>`test_data_problem_scenarios_complete[data_quality]` (test_missions, 5.9s) | PASS |
| 5 | Contradictory observations | `test_conflict_raises_uncertainty` (test_geo, 0.0s) | PASS |
| 6 | Invalid sensor readings | `test_validation_flags` (test_geo, 0.0s)<br>`test_data_problem_scenarios_complete[data_quality]` (test_missions, 5.9s) | PASS |
| 7 | Blocked route with an alternative path | `test_blocked_route_replans` (test_missions, 6.4s)<br>`test_blocked_replan_and_no_alternative` (test_geo, 0.0s)<br>`test_closure_on_return_path_is_detoured` (test_missions, 12.1s) | PASS |
| 8 | Blocked route without an alternative | `test_blocked_without_alternative_skips_safely` (test_missions, 6.0s)<br>`test_closure_turnaround_on_one_way` (test_simulator, 1.6s) | PASS |
| 9 | Weather API timeout | `test_weather_timeout_retried` (test_missions, 6.3s) | PASS |
| 10 | Invalid LLM tool response | `test_llm_unauthorized_and_invalid_calls_blocked` (test_missions, 0.3s)<br>`test_llm_no_tool_call_nudged_then_terminated` (test_missions, 0.3s) | PASS |
| 11 | Unauthorized tool request | `test_llm_unauthorized_and_invalid_calls_blocked` (test_missions, 0.3s)<br>`test_llm_cannot_create_work_order_without_evidence` (test_missions, 0.4s)<br>`test_network_allowlist` (test_untrusted, 0.0s) | PASS |
| 12 | Malicious road notice | `test_malicious_notice_quarantined` (test_missions, 5.8s)<br>`test_injection_quarantined[×5]` (test_untrusted, 0.0s)<br>`test_hidden_and_obfuscated_attacks_are_flagged[×21]` (test_untrusted_hardening, 0.0s)<br>`test_benign_text_is_not_quarantined[×8]` (test_untrusted_hardening, 0.0s) | PASS |
| 13 | Duplicate trigger | `test_duplicate_trigger_rejected` (test_missions, 0.5s)<br>`test_scheduler_slots_and_duplicate_prevention` (test_server_scheduler, 0.8s) | PASS |
| 14 | Duplicate work order | `test_duplicate_work_order_rejected` (test_storage, 0.1s)<br>`test_duplicate_work_order_is_idempotent_through_agent` (test_missions, 5.9s) | PASS |
| 15 | Robot arrival failure | `test_arrival_failure_recovered` (test_missions, 5.9s)<br>`test_arrival_failure_then_retry` (test_simulator, 0.8s) | PASS |
| 16 | Mission budget exhaustion | `test_budget_exhaustion_safe_termination` (test_missions, 4.5s) | PASS |
| 17 | Kill switch during movement | `test_kill_switch_during_movement` (test_missions, 1.3s)<br>`test_stop_flag_from_other_process_is_honoured` (test_missions, 0.7s)<br>`test_stop_during_movement_is_fast` (test_simulator, 0.6s) | PASS |
| 18 | Scheduler behaviour after cancellation | `test_scheduler_skips_while_busy_and_after_estop` (test_server_scheduler, 6.1s)<br>`test_api_validation_and_estop` (test_server_scheduler, 0.5s) | PASS |
| 19 | Successful autonomous mission completion | `test_successful_mission_with_work_order` (test_missions, 5.9s)<br>`test_api_mission_lifecycle` (test_server_scheduler, 6.4s) | PASS |
| 20 | Persistent state and trace verification | `test_persistent_state_and_trace_integrity` (test_missions, 6.4s)<br>`test_observations_append_only` (test_storage, 0.1s)<br>`test_events_append_only` (test_storage, 0.1s) | PASS |

Overall: all 20 cases pass.

Raw JUnit XML: `tests/scenarios/junit.xml`.
