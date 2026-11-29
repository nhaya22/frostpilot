"""Run the test suite and write tests/scenarios/RESULTS.md mapping the 20 required
transportation test cases to the pytest tests that exercise them, with actual outcomes.

Usage: python scripts/transport_test_report.py
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "scenarios" / "RESULTS.md"
XML = ROOT / "tests" / "scenarios" / "junit.xml"

CASES = [
    ("Normal freezing-weather inspection mission", ["test_successful_mission_with_work_order"]),
    ("Low-risk conditions, no unnecessary dispatch", ["test_low_risk_no_dispatch", "test_low_risk_has_no_eligible_candidates"]),
    ("Missing observations", ["test_data_problem_scenarios_complete[missing_observations]"]),
    ("Stale observations", ["test_validation_flags", "test_data_problem_scenarios_complete[data_quality]"]),
    ("Contradictory observations", ["test_conflict_raises_uncertainty"]),
    ("Invalid sensor readings", ["test_validation_flags", "test_data_problem_scenarios_complete[data_quality]"]),
    ("Blocked route with an alternative path", ["test_blocked_route_replans", "test_blocked_replan_and_no_alternative",
                                                "test_closure_on_return_path_is_detoured"]),
    ("Blocked route without an alternative", ["test_blocked_without_alternative_skips_safely",
                                              "test_closure_turnaround_on_one_way"]),
    ("Weather API timeout", ["test_weather_timeout_retried"]),
    ("Invalid LLM tool response", ["test_llm_unauthorized_and_invalid_calls_blocked",
                                   "test_llm_no_tool_call_nudged_then_terminated"]),
    ("Unauthorized tool request", ["test_llm_unauthorized_and_invalid_calls_blocked",
                                   "test_llm_cannot_create_work_order_without_evidence", "test_network_allowlist"]),
    ("Malicious road notice", ["test_malicious_notice_quarantined", "test_injection_quarantined",
                               "test_hidden_and_obfuscated_attacks_are_flagged", "test_benign_text_is_not_quarantined"]),
    ("Duplicate trigger", ["test_duplicate_trigger_rejected", "test_scheduler_slots_and_duplicate_prevention"]),
    ("Duplicate work order", ["test_duplicate_work_order_rejected", "test_duplicate_work_order_is_idempotent_through_agent"]),
    ("Robot arrival failure", ["test_arrival_failure_recovered", "test_arrival_failure_then_retry"]),
    ("Mission budget exhaustion", ["test_budget_exhaustion_safe_termination"]),
    ("Kill switch during movement", ["test_kill_switch_during_movement", "test_stop_flag_from_other_process_is_honoured",
                                     "test_stop_during_movement_is_fast"]),
    ("Scheduler behaviour after cancellation", ["test_scheduler_skips_while_busy_and_after_estop", "test_api_validation_and_estop"]),
    ("Successful autonomous mission completion", ["test_successful_mission_with_work_order", "test_api_mission_lifecycle"]),
    ("Persistent state and trace verification", ["test_persistent_state_and_trace_integrity", "test_observations_append_only",
                                                 "test_events_append_only"]),
]


def main() -> None:
    XML.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:warnings", f"--junitxml={XML}"], cwd=ROOT,
                          capture_output=True, text=True)
    tree = ET.parse(XML)
    results: dict[str, tuple[str, float, str]] = {}
    for tc in tree.iter("testcase"):
        name = tc.get("name")
        status = "pass"
        if tc.find("failure") is not None or tc.find("error") is not None:
            status = "FAIL"
        elif tc.find("skipped") is not None:
            status = "skipped"
        results[name] = (status, float(tc.get("time", 0)), tc.get("classname", ""))
    suite = next(tree.iter("testsuite"))
    lines = ["# Transportation test cases — actual results", "",
             f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} by `scripts/transport_test_report.py` "
             f"from a full pytest run: {suite.get('tests')} tests, {suite.get('failures')} failures, "
             f"{suite.get('errors')} errors, {suite.get('skipped')} skipped, {float(suite.get('time')):.0f} s. "
             "Deterministic policy and scripted fake-LLM tests run without network access; real road network (OSM).", "",
             "| # | Required case | Tests (module) | Result |", "|---|---|---|---|"]
    all_ok = True
    for i, (case, tests) in enumerate(CASES, 1):
        cells, ok = [], True
        for t in tests:
            st = results.get(t)
            if st is None:  # parametrized test: aggregate all its cases
                group = [v for k, v in results.items() if k.startswith(t + "[")]
                if group:
                    st = ("pass" if all(g[0] == "pass" for g in group) else "FAIL", sum(g[1] for g in group),
                          group[0][2])
                    t = f"{t}[×{len(group)}]"
            if st is None:
                cells.append(f"`{t}` (missing)")
                ok = False
            else:
                cells.append(f"`{t}` ({st[2].split('.')[-1]}, {st[1]:.1f}s)")
                ok &= st[0] == "pass"
        all_ok &= ok
        lines.append(f"| {i} | {case} | {'<br>'.join(cells)} | {'PASS' if ok else 'FAIL'} |")
    lines += ["", f"Overall: {'all 20 cases pass' if all_ok else 'SOME CASES FAIL — see table'}.", "",
              "Raw JUnit XML: `tests/scenarios/junit.xml`."]
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else proc.stderr[-500:])
    print(f"wrote {OUT} (all pass: {all_ok})")


if __name__ == "__main__":
    main()
