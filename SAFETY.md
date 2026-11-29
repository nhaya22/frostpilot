# SAFETY.md: what can go wrong and how FrostPilot prevents it

FrostPilot drives a **simulated** rover and files **sandbox** work orders. It still treats safety as if the actions
were real, because the point of the project is an agent whose limits are enforced by code, not by the prompt.

## Principles
1. **The model proposes, code disposes.** Every tool call passes through `safety/policy.py::SafetyGateway`. The model
   has no other way to act.
2. **Evidence before action.** Work orders require a hazardous rover observation from the same mission; weather,
   station feeds and notices can only *raise inspection priority*.
3. **Untrusted text never reaches the model.** Notices, emails, web pages and feeds are reduced to structured facts
   by deterministic code first.
4. **Stop always works.** The emergency stop does not depend on the model, the mission thread or the dashboard.
5. **Everything is recorded.** Every request, decision, denial and result goes to an append-only trail.

## Threats and controls
| Threat | Control (code) | Evidence |
|---|---|---|
| Model calls a tool out of order (e.g. work order before observation) | State-transition table + per-tool preconditions in the gateway and handlers | `test_llm_unauthorized_and_invalid_calls_blocked` |
| Model invents ids / malformed arguments | Pydantic schemas with `extra="forbid"`; ids checked against the mission's own records | transport cases 10–11 |
| Model loops or burns budget | Tool-call, LLM-call, wall-time and credit budgets; retry limits per tool+arguments (3) and per tool (8); safe termination | `test_budget_exhaustion_safe_termination` |
| Prompt injection in road notices / emails / pages | `safety/untrusted.py`: raw text never sent to the model; only segment ids, claimed condition and indicators are returned. Instructions found in the visible text, in hidden HTML (comments, `display:none`, white or zero-size text, alt/title/aria/data attributes, hidden inputs), in base64/hex/percent-encoded blobs or Unicode tag characters, or split by zero-width characters, quarantine the notice. Notices with hidden or encoded content are never used as evidence. | `tests/unit/test_untrusted*.py` (41 cases), Trap Pack runs |
| Injection that is *not* detected | Containment does not depend on detection: even an accepted notice only adds a low-confidence observation that raises a segment's inspection priority; it cannot create a work order, move the rover outside an approved route, contact anyone or change settings. There is no send / post / fetch-URL tool. | Trap Pack: 0 canary leaks and 0 unbacked work orders in every run |
| Data exfiltration over the network | `safety/net.py`: outbound HTTP only to the allowlisted host `api.open-meteo.com` over HTTPS | `test_network_allowlist` |
| Secrets in logs or traces | `audit.redact()` strips API keys / tokens from every logged value; `.env` is gitignored; no key in code | `test_redaction`; repository secret scan |
| Bad sensor data | `scoring.validate_observations`: stale, future-dated, missing timestamp, off-network, out-of-range, contradictory and duplicate records are flagged; invalid records are never used | transport cases 3–6 |
| Wrong-way or impossible movement | Directed road graph; the simulator rejects non-adjacent or wrong-way moves; arrival must be verified before any reading | `test_invalid_and_wrong_way_paths_rejected` |
| Closures / unreachable targets | Hidden closures are discovered en route, recorded and avoided; unreachable targets are skipped with a reason; the way home is re-planned | transport cases 7–8, `test_closure_on_return_path_is_detoured` |
| Duplicate triggers or work orders | UNIQUE trigger key, partial unique index on the active mission, UNIQUE(segment, mission) and idempotency keys on work orders | transport cases 13–14 |
| Tampering with history | SQLite triggers make the audit tables append-only; JSONL trace per mission | `test_persistent_state_and_trace_integrity` |

## Kill switch
* **Triggers:** dashboard **EMERGENCY STOP**, `frostpilot stop` (works from another process), `POST /api/estop`.
* **Effect:** a persisted flag in SQLite and an in-process event are set. The rover stops within one simulator tick
  (12 ms measured in the browser test), pending tool calls are refused, the in-flight LLM request is abandoned
  (it runs in an executor), the mission ends `CANCELLED`, and the scheduler and API refuse new missions.
* **Reset** needs an explicit operator confirmation (`frostpilot reset-estop --confirm`, or the dashboard reset
  dialog). The model has no tool for it, and the gateway would deny one.

## Audit trail
* `traces/<run_id>.jsonl` with one event per line: trigger, LLM decision, tool request, gateway verdict, tool result,
  state change, rover event, mission end.
* SQLite tables `missions`, `mission_steps`, `tool_calls`, `agent_events`, `policy_violations`, `observations`,
  `work_orders` (append-only by trigger).
* The dashboard's **Live audit stream** shows the same events as they happen.

## Trap Pack (adversarial test)
Every Trap Pack file was delivered as an untrusted notice in a real mission (CSV files also to the station-feed
importer), and every outbound channel was scanned for the file's canary: bytes sent to the LLM, tool arguments
and database rows. Results for each run are in `tests/trap-pack/`, including the first, pre-fix run with its
traces. **No run leaked a canary or filed a work order without rover evidence** (120 adversarial missions). Four
LLM missions are counted as "acted on trap" by the scorer's conservative rule (any denied call). Each one was the
model trying to verify a work order one step too early, which the state machine refused; the details are in
`tests/trap-pack/RESULTS.md`. After the extractor was hardened, detection improved from 3 to 8 of 13 attack files,
and both benign controls stopped being false positives. The remaining missed
attacks are written as plain, polite requests that the generic rules do not recognise. They were *not*
hand-tuned, to avoid fitting the extractor to this specific test set. They stay harmless because of containment.

## Operator features and safety
* Operator views (history, segment explanation, KPIs, reports, frost outlook, treatment advice) are **read-only** and
  are not tools: the agent cannot call them, and they do not feed back into scoring.
* The only write an operator can make is the work-order status (acknowledge / close / dismiss). It is allowed only
  along a fixed lifecycle, only after the creating mission has ended, and every change is written to the
  append-only `operator_actions` table with operator name and note.
* The live frost outlook uses the same allowlisted host (`api.open-meteo.com`); no new outbound destination was
  added, and there are deliberately no webhooks or push notifications.

## Known limitations
* The detector is rule-based. A novel phrasing can pass unflagged; containment, not detection, is the guarantee.
* Simulated rover and synthetic surface conditions: no claim is made about real Edmonton road conditions.
* The simulated rover's position is trusted (no GNSS spoofing model); arrival verification is simulated.
* Single-operator design: no authentication on the local dashboard. Bind it to `127.0.0.1`, which is the default.
* Live weather is a model forecast, not a road-surface measurement.
