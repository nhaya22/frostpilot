// FrostPilot operations console. Polls /api/state and /api/events; no framework.
"use strict";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, d = 2) => (n === null || n === undefined ? "—" : Number(n).toFixed(d));

let net = null, segLayers = {}, lastState = null, lastEventId = 0, currentMission = null, scenarios = [];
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
  const gj = L.geoJSON(net.geojson, {
    style: () => ({ color: "#5b7bb0", weight: 4, opacity: 0.9 }),
    onEachFeature: (f, layer) => {
      segLayers[f.properties.segment_id] = layer;
      const p = f.properties;
      layer.bindTooltip(`${esc(p.segment_id)} · ${esc(p.name)}<br>${p.road_class}${p.is_bridge ? " · bridge" : ""}${p.oneway ? " · one-way" : ""} · ${Math.round(p.length_m)} m${p.inspectable ? "" : " · junction stub"}`, { sticky: true });
    },
  }).addTo(map);
  map.fitBounds(gj.getBounds(), { padding: [30, 30] });
  L.marker(net.depot, { icon: L.divIcon({ className: "", html: '<div class="depot-icon"></div>', iconSize: [14, 14] }) })
    .bindTooltip("Depot").addTo(map);
  roverMarker = L.marker(net.depot, { icon: roverIcon(false), zIndexOffset: 1000 }).addTo(map);

  scenarios = await api("/api/scenarios");
  $("scenario").innerHTML = scenarios.map((s) => `<option value="${esc(s.name)}">${esc(s.name)}</option>`).join("");
  $("scenario").value = "blocked_reroute";
  $("scenario").onchange = showDesc; showDesc();

  $("start").onclick = startMission;
  $("estop").onclick = estop;
  $("reset").onclick = resetStop;
  $("schedOn").onchange = setScheduler;
  $("schedInt").onchange = () => $("schedOn").checked && setScheduler();
  tick(); setInterval(tick, 700);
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
    lastState = s;
    render(s);
    const mid = s.mission ? s.mission.mission_id : null;
    if (mid && mid !== currentMission) { currentMission = mid; lastEventId = 0; $("stream").innerHTML = ""; }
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
  ].join("");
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
    layer.setStyle(style);
  }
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
    $("obsBox").innerHTML = (m.observations || []).map((o) => `<div class="item ${isHaz(o) ? "haz" : "ok"}"><b>${esc(o.segment_id)}</b> ${esc(o.surface_state)} · friction ${fmt(o.friction)} · ${fmt(o.surface_temp_c, 1)} °C<div class="small">${esc(o.observation_id)} · ${esc(o.provenance)}</div></div>`).join("") || '<span class="muted">None yet</span>';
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

function addEvent(e) {
  lastEventId = Math.max(lastEventId, e.id);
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
  div.title = msg;
  div.innerHTML = `<span class="t">${esc(t)}</span><span class="k k-${esc(e.kind)}">${esc(e.kind)}</span><span class="msg">${esc(msg)}</span>`;
  const box = $("stream");
  const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  box.appendChild(div);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

init();
