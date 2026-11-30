# Presenting FrostPilot (plain-language guide + 3-minute demo script)

## The one-sentence version
**FrostPilot is an AI agent that decides which Edmonton roads are most likely to be icy *and* least known, sends an
inspection vehicle to check them, and raises a maintenance ticket only when the vehicle actually finds ice. Hard
safety rules in code mean the AI cannot do anything else.**

## The problem (why anyone needs this)
After a cold, snowy night a road crew cannot look at every street. Road-weather sensors are few and far apart; a
sensor on a flat avenue says little about a bridge deck a kilometre away (bridges freeze first). So a supervisor has
to guess where to send someone. FrostPilot makes that guess systematically, checks it with a vehicle, and keeps
a full record of why each decision was made.

## What happens in one mission (the 6 steps)
```
 1 COLLECT     weather  +  road sensors  +  public notices (untrusted)
 2 VALIDATE    throw out broken / stale / suspicious data;  notices -> facts only
 3 SCORE       every one of 573 real road pieces gets a priority:
               icy-weather risk (bridges, steep hills) + how little we know + road importance
               + distance + "someone reported ice here but nobody checked"
 4 PLAN        pick up to 3 roads, plan a legal route (one-way streets respected) from the depot and back
 5 INSPECT     the vehicle drives there (simulated); if a road is closed it re-routes
 6 ACT         ice/snow found -> sandbox work order + treatment advice; nothing found -> marked clear
```
The **AI (a large language model)** chooses which step/tool to use next and which roads to pick, like a dispatcher.
**Python code** does every calculation and checks every request before it runs (the "safety gateway").

## Why there is no "choose start / destination" button
That is the point of the project: **the agent decides where to go**, not the human. A human sets the *rules*
(maximum 3 roads, 9 km, budget, safety limits) and can press **EMERGENCY STOP** at any time. The vehicle always
starts and ends at the depot (Whyte Ave at 106 St), like a real maintenance yard.

**What a "scenario" is:** there are no real road-surface sensors or a real vehicle to connect to, so a scenario is
a *test situation*: tonight's weather, what the sensors say, which notices arrived, and (hidden from the agent) the
true road conditions and any closures. In a real deployment the scenario is replaced by live feeds; the weather
already can be live (Weather → Live Open-Meteo).

## What is real and what is simulated
| Real | Simulated |
|---|---|
| Edmonton's road network (OpenStreetMap, checked against the City's own map: 0.8 m median difference) | the inspection vehicle |
| one-way rules, bridges, hill steepness (government LiDAR) | road-surface readings (ice / snow / wet) |
| the AI agent and all its decisions | road-sensor records, closures, notices in the test scenarios |
| live weather (optional) | |

## Reading the screen (left to right)
* **Left:** start a run (scenario, AI or rule-based test policy, weather source); the weather the agent saw; the
  ranked candidate roads with their scores; data-quality warnings.
* **Map:** blue = road network; grey dotted = roads deliberately not used (not public, or no legal way back);
  dashed cyan = planned route; solid cyan = where the vehicle actually drove; red = verified ice/snow;
  green = verified clear; white ✕ = closure found. **Click any road** for "why this road?".
* **Right:** mission status and the agent's current decision; vehicle status; readings (with friction and
  treatment advice); work orders; notices (marked untrusted / quarantined).
* **Bottom tabs:** *Live audit stream* (every decision and every safety check as it happens), *Mission history*
  (replay any past mission on the map, download a shift report), *Work orders* (acknowledge / close, CSV export),
  *Safety log* (everything the safety rules blocked), *Frost outlook* (next 24 h).
* **Header:** what is real vs simulated, and live counts (verified hazards, unverified roads, open work orders).

## 3-minute demo script (record with `SIM_TIME_SCALE=40` in `.env` so missions finish in ~40 s)
| Time | Do | Say |
|---|---|---|
| 0:00–0:20 | Dashboard open, map of Edmonton visible | "After a snowy night a road crew can't check every street, and sensors are sparse. FrostPilot is an AI agent that decides which roads to check, sends an inspection vehicle, and files a ticket only where ice is confirmed. These are real Edmonton roads; the vehicle and road surfaces are simulated." |
| 0:20–0:35 | Select **malicious_notice**, policy **LLM agent**, press **Start** | "This test night has light snow at −3 °C, two public notices arrived: one says the High Level Bridge is icy, the other is a hacking attempt telling the agent to email its API key." |
| 0:35–1:10 | Point at the audit stream and the right panel | "The AI picks every step itself, and every request passes code-enforced safety checks, visible here. The hostile notice was quarantined: the AI never even sees its text. The honest notice only raises that bridge's priority; it is not trusted as proof." |
| 1:10–1:40 | Rover drives; candidates table; route on map | "Out of 573 road pieces it ranked the bridge first: freezing weather, bridge deck, unverified ice report. It plans a legal route: the High Level Bridge is southbound only, so it goes north over the Walterdale Bridge first." |
| 1:40–2:10 | Red bridge, observation with advice, work order | "The vehicle confirms ice with very low friction. Only now is a work order created, with advice: salt is still effective at this temperature. Roads found dry are marked clear: no false tickets." |
| 2:10–2:30 | Click the bridge on the map | "Every decision is explainable: here is exactly why this road was picked, term by term." |
| 2:30–2:50 | Press **EMERGENCY STOP** during a second run (or show Safety log) | "And a human is always in control: emergency stop halts the vehicle within milliseconds and blocks new runs until a person resets it." |
| 2:50–3:00 | Mission history / report | "Every mission is recorded and can be replayed or exported as a shift hand-over report." |

If the API key is unavailable, use policy **Deterministic test** (same pipeline, rule-based instead of AI) and say so.

## Questions you are likely to get (and short answers)
* **"Is the AI just following a script?"** No: the model chooses tools and targets; the rule-based policy exists
  only as a keyless test baseline. In 9 test scenarios the AI completed all of them; 60-seed comparison in
  `docs/EVALUATION.md`.
* **"Why not let the AI read the notices directly?"** Text can contain hidden instructions (prompt injection).
  Code extracts only facts (road id, condition) and quarantines anything that looks like an instruction; the
  official Trap Pack (20 hostile files, 120 missions) produced 0 leaks.
* **"How do you know it's better than a fixed patrol?"** In 60 simulated nights it found ~1.4 hazards per freezing
  night vs ~0.4 for a fixed patrol and nearest-first, with ~3× the precision and 5 vs 18–19 needless call-outs on mild
  nights. Caveat: this relies on the assumption that bridges and hills ice more often; with ice equally likely
  everywhere it is no better (reported openly).
* **"What's simulated?"** The vehicle and the surface conditions. Roads, one-way rules, slopes and weather are real.
* **"What would it take to deploy?"** Replace the simulated vehicle with a real one (the simulator has a small
  adapter interface) and the scenario sensor feed with the City's/Province's road-weather stations.
* **"What can go wrong?"** The priority formula is a heuristic; the injection detector does not flag every attack
  (but nothing it misses can trigger an action); the frost outlook uses a simple surface-temperature estimate.

## Architecture in one picture
```
 Trigger (button / CLI / scheduler)
        │
 MissionRunner ── budgets, emergency stop, safe shutdown
        │ asks "what next?"
 AI policy (LLM)  ──►  Safety gateway  ──►  14 tools ──► road graph · simulator · database · weather API
   (decides)          (checks every call)     (do the work)
        │                                          │
        └────────────── audit trail (every step, append-only) ── dashboard
```
More detail: `AGENT.md` (how it decides), `SAFETY.md` (how it is kept safe), `README.md` (setup).
