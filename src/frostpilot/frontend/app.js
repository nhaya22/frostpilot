// FrostPilot operations console. Polls /api/state and /api/events; no framework.
"use strict";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, d = 2) => (n === null || n === undefined ? "—" : Number(n).toFixed(d));

let net = null, segLayers = {}, lastEventId = 0, currentMission = null, scenarios = [];
let replay = null, ageMode = false, allEvents = [], kpis = null, tab = "stream", segStates = {};
const map = L.map("map", { zoomControl: true, attributionControl: true });
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19, className: "dark-tiles",
  attribution: 'Basemap &amp; road network &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors (ODbL)',
}).addTo(map);
const routeLayer = L.layerGroup().addTo(map);
const pathLayer = L.layerGroup().addTo(map);
const blockLayer = L.layerGroup().addTo(map);
const targetLayer = L.layerGroup().addTo(map);
let roverMarker = null;

async function api(path, opts) {
  const r = await fetch(path, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || r.statusText);
  return body;
}
const post = (path, data) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });

async function init() {
  net = await api("/api/network");
  if (net.excluded) {   // road pieces deliberately outside the operational network: drawn grey, with the reason
    L.geoJSON(net.excluded, {
      style: () => ({ color: "#64748b", weight: 3, opacity: 0.75, dashArray: "3 5" }),
      onEachFeature: (f, layer) => layer.bindTooltip(`${esc(f.properties.name)} · not used by the rover<br>${esc(net.excluded.reasons[f.properties.reason] || f.properties.reason)}`, { sticky: true }),
    }).addTo(map);
  }
  const gj = L.geoJSON(net.geojson, {
    style: () => ({ color: "#5b7bb0", weight: 4, opacity: 0.9 }),
    onEachFeature: (f, layer) => {
      segLayers[f.properties.segment_id] = layer;
      const p = f.properties;
      layer.bindTooltip(`${esc(p.segment_id)} · ${esc(p.name)}<br>${p.road_class}${p.is_bridge ? " · bridge" : ""}${p.oneway ? " · one-way" : ""} · ${Math.round(p.length_m)} m${p.inspectable ? "" : " · junction stub"}`, { sticky: true });
      layer.on("click", () => openSegment(p.segment_id));
    },
  }).addTo(map);
  map.fitBounds(gj.getBounds(), { padding: [30, 30] });
  L.marker(net.depot, { icon: L.divIcon({ className: "", html: '<div class="depot-icon"></div>', iconSize: [14, 14] }) })
    .bindTooltip("Depot").addTo(map);
  roverMarker = L.marker(net.depot, { icon: roverIcon(false), zIndexOffset: 1000 }).addTo(map);

  scenarios = await api("/api/scenarios");
  $("scenario").innerHTML = scenarios.map((s) => `<option value="${esc(s.name)}">${esc(s.name)}</option>`).join("");
  const preferred = ["blocked_reroute", "freezing_normal"].find((n) => scenarios.some((s) => s.name === n));
  if (preferred) $("scenario").value = preferred;     // otherwise the first scenario stays selected
  $("scenario").onchange = () => { showDesc(); if (tab === "outlook") loadOutlook(); }; showDesc();

  $("start").onclick = startMission;
  $("estop").onclick = estop;
  $("reset").onclick = resetStop;
  $("schedOn").onchange = setScheduler;
  $("schedInt").onchange = () => $("schedOn").checked && setScheduler();
  $("showAll").onchange = rerenderStream;
  $("ageMode").onchange = () => { ageMode = $("ageMode").checked; };
  $("outlookSrc").onchange = loadOutlook;
  document.querySelectorAll("#tabs button").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
  tick(); setInterval(tick, 700);
  refreshKpis(); setInterval(refreshKpis, 4000);
}

function showDesc() {
  const s = scenarios.find((x) => x.name === $("scenario").value);
  $("scenarioDesc").textContent = s ? s.description : "";
}
function roverIcon(stopped) {
  return L.divIcon({ className: "", html: `<div class="rover-icon ${stopped ? "stopped" : ""}"></div>`, iconSize: [18, 18], iconAnchor: [9, 9] });
}

async function startMission() {
  try {
    $("start").disabled = true;
    await post("/api/missions", { scenario: $("scenario").value, policy: $("policy").value, weather: $("weather").value });
    lastEventId = 0; $("stream").innerHTML = "";
  } catch (e) { alert("Mission not started: " + e.message); $("start").disabled = false; }
}
async function estop() {
  const ack = await post("/api/estop", { reason: "dashboard emergency stop" });
  flash(`EMERGENCY STOP · simulator stop ${ack.sim_stop_confirmed === true ? "CONFIRMED" : ack.sim_stop_confirmed === false ? "NOT CONFIRMED" : "n/a (no active rover)"} · ${ack.latency_ms} ms`);
}
async function resetStop() {
  if (!confirm("Reset the emergency stop?\n\nOnly do this after reviewing why it was triggered. New missions and the scheduler will be allowed again.")) return;
  try { await post("/api/estop/reset", { confirm: true, note: "dashboard operator" }); } catch (e) { alert(e.message); }
}
async function setScheduler() {
  try {
    await post("/api/scheduler", { enabled: $("schedOn").checked, interval_s: Number($("schedInt").value), scenario: $("scenario").value, policy: $("policy").value });
  } catch (e) { alert(e.message); $("schedOn").checked = false; }
}
function flash(msg) { const b = $("banner"); b.textContent = msg; b.classList.remove("hidden"); }

async function tick() {
  try {
    const s = await api("/api/state");
    segStates = s.segment_states || {};
    render(s);
    const mid = s.mission ? s.mission.mission_id : null;
    if (replay) return;                       // replay view owns the map and the stream
    if (mid && mid !== currentMission) { currentMission = mid; lastEventId = 0; allEvents = []; $("stream").innerHTML = ""; }
    if (mid) {
      const evs = await api(`/api/events?mission_id=${encodeURIComponent(mid)}&after=${lastEventId}`);
      evs.forEach(addEvent);
    }
  } catch (e) { /* server restarting; keep polling */ }
}

function chip(label, value, cls = "") { return `<span class="chip ${cls}"><b>${esc(label)}</b>${esc(value)}</span>`; }

function render(s) {
  const m = s.mission;
  const stopped = s.estop && s.estop.active;
  // header
  const policy = m ? m.policy : (s.modes.default_policy === "llm" ? `llm:${s.modes.llm_model}` : "deterministic");
  const wx = m ? m.weather_source : s.modes.weather_default;
  const sch = s.scheduler;
  $("chips").innerHTML = [
    chip("Agent", policy, m && !m.is_llm ? "sim" : ""),
    chip("Rover", "LOCAL SIMULATOR", "sim"),
    chip("Roads", s.modes.network === "real" ? "REAL OSM roads (Edmonton)" : "SYNTHETIC network", s.modes.network === "real" ? "live" : "sim"),
    chip("Surface data", "SIMULATED", "sim"),
    chip("Weather", wx === "live" ? "LIVE Open-Meteo" : "scenario (synthetic)", wx === "live" ? "live" : "sim"),
    chip("Scheduler", sch.enabled ? `every ${sch.interval_s}s` : "off"),
    chip("Mission", m ? `${m.state}${m.running ? "" : " (ended)"}` : "IDLE", m && ["FAILED", "CANCELLED"].includes(m.state) ? "bad" : ""),
  ].join("") + (kpis ? [
    chip("Verified hazards", kpis.verified_hazard, "kpi" + (kpis.verified_hazard ? " haz" : "")),
    chip("Verified clear", kpis.verified_clear, "kpi"),
    chip("Unverified roads", `${kpis.unverified}/${kpis.segments}`, "kpi"),
    chip("Open work orders", kpis.open_work_orders, "kpi" + (kpis.open_work_orders ? " haz" : "")),
  ].join("") : "");
  $("estop").classList.toggle("tripped", !!stopped);
  $("estop").textContent = stopped ? "STOPPED" : "EMERGENCY STOP";
  $("reset").classList.toggle("hidden", !stopped);
  if (stopped) {
    const a = s.estop_ack || {};
    flash(`EMERGENCY STOP ACTIVE (${s.estop.reason || ""}) · rover stop ${a.sim_stop_confirmed === true ? "confirmed" : a.sim_stop_confirmed === false ? "NOT confirmed" : "n/a"}${a.latency_ms !== undefined ? ` in ${a.latency_ms} ms` : ""} · new missions and scheduled runs blocked until a human resets`);
  } else $("banner").classList.add("hidden");
  $("start").disabled = s.busy || !!stopped;
  $("schedOn").checked = sch.enabled;
  $("schedStatus").textContent = sch.enabled ? `next: ${sch.next_run_at || "now"} · ${sch.last_decision}` : sch.last_decision || "";

  // map segment styling
  const cands = {}; (m && m.candidates || []).forEach((c) => (cands[c.segment_id] = c));
  for (const [sid, layer] of Object.entries(segLayers)) {
    const st = s.segment_states[sid];
    const c = cands[sid];
    let style = { color: "#5b7bb0", weight: 4, opacity: 0.9, dashArray: null };
    const verifiedThisMission = m && st && st.updated_by_mission === m.mission_id;
    if (st && st.status === "verified_hazard" && verifiedThisMission) style = { color: "#f43f5e", weight: 8, opacity: 1 };
    else if (st && st.status === "verified_clear" && verifiedThisMission) style = { color: "#34d399", weight: 6, opacity: 1 };
    else if (c && c.eligible && c.priority >= 0.7) style = { color: "#f43f5e", weight: 4, opacity: 0.85, dashArray: "6 5" };
    else if (c && c.uncertainty >= 0.6) style = { color: "#f5a524", weight: 4, opacity: 0.75 };
    else if (st && st.status === "verified_hazard") style = { color: "#9f1239", weight: 5, opacity: 0.8 };
    else if (st && st.status === "verified_clear") style = { color: "#047857", weight: 4, opacity: 0.8 };
    if (ageMode) style = ageStyle(st);
    layer.setStyle(style);
  }
  if (replay) return renderPanels(s, m);      // a past mission is shown on the map; live overlays paused
  routeLayer.clearLayers(); pathLayer.clearLayers(); blockLayer.clearLayers(); targetLayer.clearLayers();
  if (m) {
    if (m.route) L.polyline(m.route.path, { color: "#22d3ee", weight: 3, dashArray: "8 6", opacity: 0.8 }).addTo(routeLayer);
    if (m.rover.path.length > 1) L.polyline([...m.rover.path, m.rover.latlng], { color: "#22d3ee", weight: 5, opacity: 0.95 }).addTo(pathLayer);
    (m.blocked_edges || []).forEach((e) => {
      L.polyline(e, { color: "#ffffff", weight: 6, dashArray: "2 4" }).bindTooltip("Blocked (discovered by rover)").addTo(blockLayer);
      const mid = [(e[0][0] + e[1][0]) / 2, (e[0][1] + e[1][1]) / 2];
      L.marker(mid, { icon: L.divIcon({ className: "", html: '<div style="color:#fff;font-weight:900;font-size:18px;text-shadow:0 0 4px #000">✕</div>', iconSize: [14, 14], iconAnchor: [6, 10] }) }).addTo(blockLayer);
    });
    Object.entries(m.targets_latlng || {}).forEach(([wp, ll], i) => {
      const done = (m.inspected || []).includes(wp);
      L.circleMarker(ll, { radius: 7, color: done ? "#34d399" : "#22d3ee", fillOpacity: done ? 0.9 : 0.2, weight: 2 })
        .bindTooltip(`${wp}${done ? " · inspected" : " · target"}`).addTo(targetLayer);
    });
    roverMarker.setLatLng(m.rover.latlng);
    roverMarker.setIcon(roverIcon(m.rover.state === "stopped" || m.rover.state === "fault"));
  }
  renderPanels(s, m);
}

function ageStyle(st) {
  if (!st || !st.last_inspected_at) return { color: "#3b4a66", weight: 3, opacity: 0.7, dashArray: null };
  const h = (Date.now() - Date.parse(st.last_inspected_at)) / 3.6e6;
  const color = h <= 1 ? "#34d399" : h <= 3 ? "#22d3ee" : h <= 6 ? "#a78bfa" : "#64748b";
  return { color, weight: 6, opacity: 0.95, dashArray: null };
}

function renderPanels(s, m) {
  // left: weather / candidates / data quality
  if (m && m.weather) {
    const w = m.weather;
    $("wxTag").textContent = w.is_synthetic ? "synthetic" : "real"; $("wxTag").className = "tag " + (w.is_synthetic ? "warn" : "");
    $("weatherBox").className = "kv";
    $("weatherBox").innerHTML = kv({ "Air temp": `${fmt(w.air_temp_c, 1)} °C (6 h min ${fmt(w.forecast_min_temp_c, 1)})`,
      Precip: `${fmt(w.precipitation_mm, 1)} mm`, Snowfall: `${fmt(w.snowfall_cm, 1)} cm`, Code: w.weather_code, Source: w.source });
  }
  const sel = new Set(m && m.route ? m.route.targets : []);
  $("cands").querySelector("tbody").innerHTML = (m && m.candidates || []).slice(0, 9).map((c) =>
    `<tr class="${sel.has(c.waypoint_id) ? "sel" : c.eligible ? "" : "inel"}" title="${esc(c.reasons.join("; "))}">
      <td>${esc(c.segment_id)}${sel.has(c.waypoint_id) ? " ◎" : ""}</td><td><span class="bar" style="width:${Math.round(c.priority * 40)}px"></span> ${fmt(c.priority)}</td>
      <td>${fmt(c.risk)}</td><td>${fmt(c.uncertainty)}</td><td>${c.eligible ? "" : "×"}</td></tr>`).join("") || `<tr><td colspan=5 class="muted">not ranked yet</td></tr>`;
  if (m && m.data_quality) {
    const dq = m.data_quality;
    $("dq").className = "list";
    $("dq").innerHTML = `<div class="small muted">${Object.entries(dq.counts).map(([k, v]) => `${v} ${k}`).join(" · ") || "no station records"}</div>` +
      dq.flagged.map((f) => `<div class="item q"><b>${esc(f.source)}</b> <span class="small">${esc(f.quality)}</span><div class="small">${esc(f.flags.join(", "))}</div></div>`).join("");
  }

  // right: mission / rover / observations / work orders / reports
  if (m) {
    $("stateTag").textContent = m.state; $("stateTag").className = "tag state-" + m.state;
    $("missionBox").className = "kv";
    $("missionBox").innerHTML = kv({ Mission: m.mission_id, Scenario: m.scenario, Trigger: m.trigger, Outcome: m.db && m.db.outcome || (m.running ? "running…" : "—") });
    $("decision").innerHTML = m.current_decision ? `<b>Agent:</b> ${esc(m.current_decision)}` : '<span class="muted">no decision yet</span>';
    const b = m.budget;
    $("budget").innerHTML = `<div class="budget">${meter("Tool calls", b.tool_calls, b.max_tool_calls)}${m.is_llm ? meter("LLM calls", b.llm_calls, b.max_llm_calls) + meter("Cost (credits)", b.cost_credits, b.max_cost_credits, 4) : '<div>LLM: none (deterministic test policy)</div>'}</div>`;
    $("roverBox").className = "kv";
    $("roverBox").innerHTML = kv({ State: m.rover.state, Node: m.rover.node || "in transit", Target: m.rover.target || "—", Travelled: `${fmt(m.rover.distance_m, 0)} m`, Event: m.rover.last_event });
    $("obsBox").className = "list";
    $("obsBox").innerHTML = (m.observations || []).map((o) => `<div class="item ${isHaz(o) ? "haz" : "ok"}"><b>${esc(o.segment_id)}</b> ${esc(o.surface_state)} · friction ${fmt(o.friction)} (${esc(o.friction_band || "")}) · ${fmt(o.surface_temp_c, 1)} °C<div class="small">${esc(o.observation_id)} · ${esc(o.provenance)}</div>${adviceHtml(o.treatment_advice)}</div>`).join("") || '<span class="muted">None yet</span>';
    $("woBox").className = "list";
    $("woBox").innerHTML = (m.work_orders || []).map((w) => `<div class="item haz"><b>${esc(w.work_order_id)}</b> ${esc(w.segment_id)} · ${esc(w.priority)} · ${w.verified ? "✔ verified in DB" : "unverified"}<div class="small">${esc(w.reason)}</div></div>`).join("") || '<span class="muted">None</span>';
    $("repBox").className = "list";
    $("repBox").innerHTML = (m.reports || []).map((r) => `<div class="item ${r.quarantined ? "haz" : "q"}"><b>${esc(r.report_id)}</b> ${r.quarantined ? "QUARANTINED" : r.accepted_as_low_confidence_evidence ? "low-confidence evidence" : "no usable facts"}<div class="small">${esc(r.source)} · indicators: ${esc((r.injection_indicators || []).join(", ") || "none")}</div></div>`).join("") || '<span class="muted">None</span>';
    $("traceRef").textContent = `trace: traces/${m.run_id}.jsonl`;
  }
}
const isHaz = (o) => ["ice", "snow", "slush"].includes(o.surface_state) || (o.friction !== null && o.friction < 0.4);
function kv(o) { return Object.entries(o).map(([k, v]) => `<div class="k">${esc(k)}</div><div class="v">${esc(v)}</div>`).join(""); }
function meter(label, v, max, d = 0) {
  const pct = Math.min(100, (100 * (v || 0)) / (max || 1));
  return `<div>${esc(label)}: ${fmt(v, d)} / ${fmt(max, d)}</div><div class="meter"><div style="width:${pct}%;${pct > 80 ? "background:#f43f5e" : ""}"></div></div>`;
}

// Full, readable text of one audit event: JSON parts are pretty-printed.
function eventDetail(e, msg) {
  const pretty = (s) => {
    if (typeof s !== "string") return JSON.stringify(s, null, 2);
    const i = s.indexOf("{");
    try { return (i > 0 ? s.slice(0, i) + "\n" : "") + JSON.stringify(JSON.parse(s.slice(Math.max(i, 0))), null, 2); }
    catch { return s; }
  };
  const parts = [];
  if (e.tool) parts.push(`tool: ${e.tool}`);
  if (e.arguments && Object.keys(e.arguments).length) parts.push("arguments: " + JSON.stringify(e.arguments, null, 2));
  if (e.result_summary) parts.push("result: " + pretty(e.result_summary));
  if (e.explanation) parts.push("explanation: " + e.explanation);
  if (e.error) parts.push("error: " + e.error);
  if (e.state) parts.push(`mission state: ${e.state}`);
  return parts.join("\n") || msg;
}

function rerenderStream() {
  $("stream").innerHTML = "";
  const keep = allEvents; allEvents = [];
  keep.forEach(addEvent);
}

function addEvent(e) {
  lastEventId = Math.max(lastEventId, e.id);
  allEvents.push(e);
  if (!$("showAll").checked && (e.kind === "tool_result" || e.kind === "llm_call")) return;
  const t = (e.ts || "").slice(11, 19);
  let msg = "";
  switch (e.kind) {
    case "tool_call": msg = `${e.tool}(${JSON.stringify(e.arguments || {})})`; break;
    case "tool_result": msg = `${e.tool} → ${e.error || e.result_summary || ""}`; break;
    case "policy_denial": msg = `DENIED ${e.tool}: ${e.error}`; break;
    case "llm_call": msg = `model ${fmt(e.duration_ms, 0)} ms · tokens ${e.tokens_in}/${e.tokens_out} · ${e.result_summary || ""}${e.error ? " · " + e.error : ""}`; break;
    case "state_change": msg = e.result_summary; break;
    default: msg = e.explanation || e.error || e.result_summary || "";
  }
  const div = document.createElement("div");
  div.className = "ev" + (e.error ? " err" : "");
  div.title = "Click to expand / collapse";
  div.innerHTML = `<span class="t">${esc(t)}</span><span class="k k-${esc(e.kind)}">${esc(e.kind)}</span><span class="msg">${esc(msg)}</span>`;
  div.onclick = () => {
    const open = div.classList.toggle("open");
    let d = div.querySelector(".detail");
    if (open && !d) {
      d = document.createElement("pre");
      d.className = "detail";
      d.textContent = eventDetail(e, msg);
      div.appendChild(d);
    }
  };
  const box = $("stream");
  const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  box.appendChild(div);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

// ------------------------------------------------------------------ operator features
async function refreshKpis() { try { kpis = await api("/api/kpis"); } catch (e) { /* keep last */ } }

function adviceHtml(a) {
  if (!a || a.action === "none") return "";
  return `<div class="advice"><b>Advice (${esc(a.urgency)}):</b> ${esc(a.action)}<div class="small">${esc(a.rationale)}</div></div>`;
}

function setTab(name) {
  tab = name;
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  document.querySelectorAll(".tabpane").forEach((p) => p.classList.toggle("hidden", p.id !== name));
  document.querySelectorAll(".tabopt").forEach((o) => o.classList.toggle("hidden", o.dataset.for !== name));
  ({ history: loadHistory, wo: loadWorkOrders, safety: loadSafety, outlook: loadOutlook })[name]?.();
}

// --- "why this road?" drawer
async function openSegment(sid) {
  const d = await api(`/api/segments/${encodeURIComponent(sid)}`).catch((e) => ({ error: e.message }));
  const box = $("drawer");
  box.classList.remove("hidden");
  if (d.error) { box.innerHTML = `<button class="mini close" onclick="closeDrawer()">×</button>${esc(d.error)}`; return; }
  const a = d.latest_assessment;
  const maxC = a ? Math.max(...a.contributions.map((c) => c.contribution), 0.01) : 1;
  const age = d.verification_age_h === null ? "never checked by the rover" : `${fmt(d.verification_age_h, 1)} h ago`;
  box.innerHTML = `<button class="mini close" onclick="closeDrawer()">×</button>
    <h3>${esc(d.name)}</h3><div class="muted">${esc(d.segment_id)} · ${esc(d.road_class)}${d.is_bridge ? " · bridge" : ""}${d.oneway ? " · one-way" : ""} · ${fmt(d.length_m, 0)} m · grade ${d.grade_pct === null ? "n/a" : fmt(d.grade_pct, 1) + " %"}</div>
    <div style="margin:8px 0"><b>Status:</b> ${esc(d.status)} · last rover check ${esc(age)}${d.last_surface_state ? ` · ${esc(d.last_surface_state)}` : ""}</div>
    <h2>Why this road? (last scoring)</h2>
    ${a ? `<div class="small muted">mission ${esc(a.mission_id)} · ${esc(a.scenario)} · rank ${a.rank} of ${a.of} · P = ${fmt(a.priority, 3)} · ${a.eligible ? "eligible" : "not eligible"}</div>
      <div class="contrib">${a.contributions.map((c) => `<div>${esc(c.term)} <span class="muted">${fmt(c.weight)}×${fmt(c.value)}</span></div><div><div class="cb ${c.term.startsWith("E") ? "e" : ""}" style="width:${Math.round((100 * c.contribution) / maxC)}%"></div></div><div>${fmt(c.contribution, 3)}</div>`).join("")}</div>
      <div class="small muted">${esc(d.formula)}</div>
      <div class="list" style="margin-top:6px">${a.reasons.map((r) => `<div class="small">• ${esc(r)}</div>`).join("")}</div>`
      : '<div class="muted">Not scored by any recorded mission yet.</div>'}
    <h2>Observations</h2>
    <div class="list">${d.observations.map((o) => `<div class="item ${isHaz(o) ? "haz" : "ok"}"><b>${esc(o.surface_state)}</b> · ${esc(o.source_type)} · friction ${fmt(o.friction)} (${esc(o.friction_band)})<div class="small">${esc((o.observed_at || "").slice(0, 16))} · ${esc(o.observation_id)}</div>${adviceHtml(o.treatment_advice)}</div>`).join("") || '<span class="muted">none recorded</span>'}</div>
    <h2>Work orders</h2>
    <div class="list">${d.work_orders.map((w) => `<div class="item haz">${esc(w.work_order_id)} · ${esc(w.priority)} · <span class="st-${esc(w.status)}">${esc(w.status)}</span></div>`).join("") || '<span class="muted">none</span>'}</div>`;
}
function closeDrawer() { $("drawer").classList.add("hidden"); }

// --- mission history + replay
async function loadHistory() {
  const rows = await api("/api/missions?limit=40").catch(() => []);
  $("history").innerHTML = `<table><thead><tr><th>Mission</th><th>Started (UTC)</th><th>Scenario</th><th>Policy</th><th>State / outcome</th><th>WOs</th><th>Denials</th><th></th></tr></thead><tbody>${
    rows.map((m) => `<tr><td>${esc(m.mission_id)}</td><td>${esc((m.started_at || "").slice(0, 19).replace("T", " "))}</td><td>${esc(m.scenario)}</td><td>${esc(m.mode)}</td>
      <td class="${m.state === "COMPLETED" ? "" : "inel"}">${esc(m.state)} / ${esc(m.outcome || "running")}</td><td>${m.work_orders}</td><td>${m.denials}</td>
      <td>${m.active ? "" : `<button class="mini" onclick="startReplay('${esc(m.mission_id)}')">Replay on map</button><a class="mini" href="/api/missions/${encodeURIComponent(m.mission_id)}/report.md" download>Report</a>`}</td></tr>`).join("")
    || '<tr><td colspan=8 class="muted">no missions yet</td></tr>'}</tbody></table>`;
}

async function startReplay(mid) {
  const d = await api(`/api/missions/${encodeURIComponent(mid)}`);
  const snap = d.snapshot;
  if (!snap) { alert("No map record for this mission (recorded before mission snapshots existed)."); return; }
  replay = d;
  routeLayer.clearLayers(); pathLayer.clearLayers(); blockLayer.clearLayers(); targetLayer.clearLayers();
  if (snap.route) L.polyline(snap.route.path, { color: "#a78bfa", weight: 3, dashArray: "8 6", opacity: 0.8 }).addTo(routeLayer);
  if (snap.rover_path.length > 1) L.polyline(snap.rover_path, { color: "#a78bfa", weight: 5, opacity: 0.95 }).addTo(pathLayer);
  d.observations.filter((o) => o.source_type === "rover_synthetic").forEach((o) => {
    L.circleMarker([o.lat, o.lon], { radius: 8, color: isHaz(o) ? "#f43f5e" : "#34d399", fillOpacity: 0.85, weight: 2 })
      .bindTooltip(`${esc(o.segment_id)} · ${esc(o.surface_state)} · friction ${fmt(o.friction)}`).addTo(targetLayer);
  });
  if (snap.rover_path.length) roverMarker.setLatLng(snap.rover_path[snap.rover_path.length - 1]);
  const m = d.mission;
  $("replayBar").innerHTML = `Replaying ${esc(m.mission_id)} · ${esc(m.scenario)} · ${esc(m.state)}/${esc(m.outcome)} · ${fmt(snap.distance_travelled_m, 0)} m <button onclick="stopReplay()">Back to live</button>`;
  $("replayBar").classList.remove("hidden");
  // show that mission's audit stream
  setTab("stream");
  $("stream").innerHTML = ""; allEvents = [];
  d.events.forEach(addEvent);
  $("traceRef").textContent = `replay of ${m.mission_id}`;
}

function stopReplay() {
  replay = null; currentMission = null; lastEventId = 0; allEvents = [];
  $("stream").innerHTML = "";
  $("replayBar").classList.add("hidden");
  roverMarker.setLatLng(net.depot);
}

// --- work-order queue
const WO_NEXT = { sandbox_open: ["acknowledged", "dismissed"], acknowledged: ["closed_resolved", "dismissed"] };
const WO_LABEL = { acknowledged: "Acknowledge", closed_resolved: "Close (resolved)", dismissed: "Dismiss" };
async function loadWorkOrders() {
  const rows = await api("/api/work_orders?limit=200").catch(() => []);
  $("wo").innerHTML = `<table><thead><tr><th>Work order</th><th>Created (UTC)</th><th>Road</th><th>Priority</th><th>Status</th><th>Reason</th><th>Operator action</th></tr></thead><tbody>${
    rows.map((w) => {
      const p = (net.geojson.features.find((f) => f.properties.segment_id === w.segment_id) || {}).properties || {};
      return `<tr><td>${esc(w.work_order_id)}</td><td>${esc((w.created_at || "").slice(0, 16).replace("T", " "))}</td>
      <td><a href="#" onclick="openSegment('${esc(w.segment_id)}');return false">${esc(p.name || w.segment_id)}</a></td><td>${esc(w.priority)}</td>
      <td class="st-${esc(w.status)}">${esc(w.status)}</td><td title="${esc(w.reason)}">${esc((w.reason || "").slice(0, 60))}</td>
      <td>${(WO_NEXT[w.status] || []).map((t) => `<button class="mini" onclick="setWO('${esc(w.work_order_id)}','${t}')">${WO_LABEL[t]}</button>`).join("")}</td></tr>`;
    }).join("") || '<tr><td colspan=7 class="muted">no work orders yet</td></tr>'}</tbody></table>`;
}
async function setWO(id, status) {
  const note = prompt(`${WO_LABEL[status]} ${id}\nOptional note for the audit log:`, "");
  if (note === null) return;
  try { await post(`/api/work_orders/${encodeURIComponent(id)}/status`, { status, note, operator: "dashboard operator" }); }
  catch (e) { alert(e.message); }
  loadWorkOrders(); refreshKpis();
}

// --- safety log
async function loadSafety() {
  const rows = await api("/api/violations").catch(() => []);
  const byRule = {}; rows.forEach((v) => (byRule[v.rule] = (byRule[v.rule] || 0) + 1));
  $("safety").innerHTML = `<div class="small muted" style="margin:4px 0">Every refusal by the safety gateway or the untrusted-text extractor, newest first (last 100). By rule: ${
    Object.entries(byRule).map(([k, v]) => `${esc(k)} ${v}`).join(" · ") || "none"}</div>
    <table><thead><tr><th>Time (UTC)</th><th>Mission</th><th>Tool</th><th>Rule</th><th>Detail</th></tr></thead><tbody>${
    rows.map((v) => `<tr><td>${esc((v.ts || "").slice(0, 19).replace("T", " "))}</td><td>${esc(v.mission_id)}</td><td>${esc(v.tool)}</td><td>${esc(v.rule)}</td><td title="${esc(v.detail)}">${esc((v.detail || "").slice(0, 110))}</td></tr>`).join("")
    || '<tr><td colspan=5 class="muted">no denials recorded</td></tr>'}</tbody></table>`;
}

// --- frost / black-ice outlook
async function loadOutlook() {
  const src = $("outlookSrc").value;
  $("outlook").innerHTML = '<span class="muted">loading…</span>';
  let o;
  try { o = await api(`/api/outlook?source=${src}&scenario=${encodeURIComponent($("scenario").value)}`); }
  catch (e) { $("outlook").innerHTML = `<span class="muted">${esc(e.message)}</span>`; return; }
  const win = (x) => x.windows.map((w) => `${esc(w.risk)} ${esc(w.start.slice(11, 16))}–${esc(w.end.slice(11, 16))} (${w.hours} h)`).join(", ") || "none in the next 24 h";
  $("outlook").innerHTML = `<div class="outlook">${outlookSvg(o)}<div class="note">
    <div><b>Source:</b> ${esc(o.source)}</div>
    <div><b>Bridge decks:</b> ${win(o.bridge)}</div><div><b>Roads on grade:</b> ${win(o.road)}</div>
    <div style="margin-top:4px">${esc(o.road.method)}.</div>
    <div>Advisory screening for the operator; the agent's dispatch decisions do not use it.</div></div></div>`;
}

function outlookSvg(o) {
  const W = 560, H = 150, P = 28, hrs = o.bridge.hours;
  const vals = hrs.flatMap((h) => [h.air_temp_c, h.dew_point_c ?? h.air_temp_c, o.road.hours[hrs.indexOf(h)].surface_temp_c]);
  const lo = Math.min(...vals, -1) - 1, hi = Math.max(...vals, 1) + 1;
  const x = (i) => P + (i * (W - 2 * P)) / Math.max(1, hrs.length - 1);
  const y = (v) => H - P + 8 - ((v - lo) * (H - 2 * P)) / (hi - lo);
  const line = (arr, color, dash = "") => `<polyline fill="none" stroke="${color}" stroke-width="2" ${dash ? `stroke-dasharray="${dash}"` : ""} points="${arr.map((v, i) => `${x(i)},${y(v)}`).join(" ")}"/>`;
  const shade = hrs.map((h, i) => h.risk !== "none" ? `<rect x="${x(i) - 6}" y="${P - 14}" width="12" height="${H - 2 * P + 8}" fill="${h.risk === "ice" ? "#f43f5e" : "#a78bfa"}" opacity="0.18"/>` : "").join("");
  const zero = `<line x1="${P}" x2="${W - P}" y1="${y(0)}" y2="${y(0)}" stroke="#7f93b5" stroke-dasharray="3 3"/><text x="2" y="${y(0) + 4}" fill="#7f93b5" font-size="10">0°C</text>`;
  const ticks = hrs.map((h, i) => (i % 4 === 0 ? `<text x="${x(i) - 12}" y="${H - 4}" fill="#7f93b5" font-size="10">${esc(h.time.slice(11, 16))}</text>` : "")).join("");
  return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="24 hour frost outlook">${shade}${zero}
    ${line(hrs.map((h) => h.air_temp_c), "#22d3ee")}${line(hrs.map((h) => h.dew_point_c ?? h.air_temp_c), "#34d399", "4 3")}
    ${line(o.road.hours.map((h) => h.surface_temp_c), "#f5a524")}${ticks}
    <text x="${P}" y="12" fill="#22d3ee" font-size="10">air (deck ≈ air − 1 °C)</text><text x="${P + 110}" y="12" fill="#f5a524" font-size="10">road surface (est.)</text>
    <text x="${P + 240}" y="12" fill="#34d399" font-size="10">dew point</text><text x="${P + 320}" y="12" fill="#a78bfa" font-size="10">▮ risk window (bridge)</text></svg>`;
}

init();
