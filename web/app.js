"use strict";
/* VayuDrishti web UI. All dynamic text goes through esc() to prevent XSS. */
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (x, d = 0) => (x === null || x === undefined || isNaN(x)) ? "-" : Number(x).toLocaleString("en-IN", { maximumFractionDigits: d });
const cls = s => String(s).replace(/ /g, "_");
const rk = c => `<span class="badge rk-${cls(c)}">${esc(c)}</span>`;
const lv = l => `<span class="badge lv-${cls(l)}">${esc(l)}</span>`;
const st = s => `<span class="badge st">${esc(s)}</span>`;
const win = w => w ? `${num(w[0])}-${num(w[1])} h` : "-";
const store = { get: k => { try { return sessionStorage.getItem(k); } catch { return null; } }, set: (k, v) => { try { sessionStorage.setItem(k, v); } catch { } }, del: k => { try { sessionStorage.removeItem(k); } catch { } } };
let token = store.get("vd_token"), user = JSON.parse(store.get("vd_user") || "null"), cid = store.get("vd_cid") || "";
const maps = [];

async function api(path, opts = {}) {
  const h = { ...(opts.headers || {}) };
  if (token) h.Authorization = "Bearer " + token;
  let body = opts.body;
  if (body && !(body instanceof FormData)) { h["Content-Type"] = "application/json"; body = JSON.stringify(body); }
  const r = await fetch(path, { method: opts.method || (body ? "POST" : "GET"), headers: h, body });
  let d = null; try { d = await r.json(); } catch { }
  if (!r.ok) { if (r.status === 401 && token) { logout(false); } throw new Error((d && d.error) || r.statusText); }
  return d;
}
const q = () => cid ? `?cyclone_id=${encodeURIComponent(cid)}` : "";
const role = () => user ? user.role : "";
const isOps = () => ["admin", "meteorologist", "disaster_manager"].includes(role());
const can = (...r) => role() === "admin" || r.includes(role());

const PAGES = [
  ["overview", "Executive Overview", pageOverview], ["monitor", "Live Monitoring", pageMonitor],
  ["detect", "Detection & Prediction", pageDetect], ["location", "My Location Risk", pageLocation],
  ["districts", "District Risk", pageDistricts], ["alerts", "Alerts & Notifications", pageAlerts],
  ["relief", "Relief Management", pageRelief, () => can("disaster_manager", "meteorologist")],
  ["upload", "Multi-Satellite Upload", pageUpload, () => can("meteorologist", "disaster_manager")],
  ["compare", "Image Comparison", pageCompare, () => can("meteorologist", "disaster_manager")],
  ["temporal", "Temporal Analysis", pageTemporal, () => can("meteorologist", "disaster_manager")],
  ["report", "Cyclone Report", pageReport, () => can("meteorologist", "disaster_manager")],
  ["analytics", "Analytics & Reports", pageAnalytics],
  ["admin", "Administration", pageAdmin, () => can("meteorologist")],
];

function nav() {
  const cur = (location.hash || "#/overview").slice(2);
  $("#nav").innerHTML = PAGES.filter(p => !p[3] || p[3]() || ["upload", "compare", "temporal"].includes(p[0])).map(p => `<a href="#/${p[0]}" class="${cur === p[0] ? "on" : ""}">${p[1]}${p[3] && !p[3]() ? " &#128274;" : ""}</a>`).join("");
  $("#whoami").textContent = user ? `${user.name || user.email} (${user.role})` : "";
  $("#loginBtn").textContent = user ? "Sign out" : "Sign in";
}

async function route() {
  nav();
  const name = (location.hash || "#/overview").slice(2) || "overview";
  const p = PAGES.find(x => x[0] === name) || PAGES[0];
  maps.splice(0).forEach(m => { try { m.remove(); } catch { } });
  const v = $("#view"); v.innerHTML = "Loading…";
  if (p[3] && !p[3]()) { v.innerHTML = `<div class="card"><h2>${esc(p[1])}</h2><p>Please sign in as a <b>meteorologist</b> or <b>disaster manager</b> to view this page (demo: <code>meteorologist@demo.local</code>). Uploading and running analysis needs the meteorologist role.</p><button class="btn" onclick="document.querySelector('#loginBtn').click()">Sign in</button></div>`; return; }
  try { await p[2](v); } catch (e) { v.innerHTML = `<div class="card"><h2>${esc(p[1])}</h2><p class="err">Could not load: ${esc(e.message)}</p></div>`; }
}

const NO_DATA = `<div class="card"><h2>No cyclone data yet</h2><p>The system has no storm loaded. Fix: set <code>VD_DEMO_MODE=1</code> in <code>.env</code> and restart (this loads a labelled SYNTHETIC demo storm), or sign in as a meteorologist and upload / import a track in Administration &rarr; Datasets.</p></div>`;
async function activeId() {
  if (cid) return cid;
  const o = await api("/api/overview" + q());
  return o && o.cyclone ? o.cyclone.id : null;
}

async function loadCyclones() {
  const list = await api("/api/cyclones");
  $("#cycSel").innerHTML = `<option value="">Active system</option>` + list.map(c => `<option value="${esc(c.id)}" ${c.id === cid ? "selected" : ""}>${esc(c.name)} [${esc(c.data_class)}]</option>`).join("");
}

function setBanner(cy) {
  const b = $("#banner");
  if (cy && cy.is_demo) { b.className = "banner demo"; b.textContent = "DEMONSTRATION MODE - this storm is SYNTHETIC replay data, not real weather. Do not use for real decisions."; }
  else if (cy && cy.data_class === "historical") { b.className = "banner demo"; b.textContent = "HISTORICAL data - not a live situation."; }
  else b.className = "banner";
}

// ---------- widgets ---------------------------------------------------------------
function table(cols, rows, onclick) {
  return `<table><thead><tr>${cols.map(c => `<th>${esc(c[0])}</th>`).join("")}</tr></thead><tbody>${rows.map((r, i) => `<tr class="${onclick ? "click" : ""}" data-i="${i}">${cols.map(c => `<td>${c[1](r)}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${cols.length}" class="mut">No records.</td></tr>`}</tbody></table>`;
}
function lineChart(title, series, labels, unit) {
  const W = 420, H = 170, P = 34, vals = series.flatMap(s => s.values.filter(v => v != null));
  if (!vals.length) return `<div class="mut">${esc(title)}: no data</div>`;
  const lo = Math.min(...vals), hi = Math.max(...vals), span = (hi - lo) || 1, n = labels.length;
  const X = i => P + i * (W - P - 8) / Math.max(n - 1, 1), Y = v => H - 22 - (v - lo) / span * (H - 40);
  const paths = series.map(s => `<polyline fill="none" stroke="${s.color}" stroke-width="2" ${s.dash ? 'stroke-dasharray="5 4"' : ""} points="${s.values.map((v, i) => v == null ? null : `${X(i)},${Y(v)}`).filter(Boolean).join(" ")}"/>`).join("");
  const leg = series.map((s, i) => `<text x="${P + i * 110}" y="12" style="fill:${s.color}">&#9632; ${esc(s.name)}</text>`).join("");
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="${esc(title)}"><text x="${P}" y="${H - 4}">${esc(labels[0])}</text><text x="${W - 70}" y="${H - 4}">${esc(labels[n - 1])}</text>
  <text x="2" y="${Y(hi) + 3}">${num(hi)}</text><text x="2" y="${Y(lo) + 3}">${num(lo)}</text><line x1="${P}" x2="${W - 8}" y1="${H - 22}" y2="${H - 22}" stroke="#ccd"/>${paths}${leg}</svg><div class="mut" style="font-size:11px">${esc(title)} (${esc(unit)})</div>`;
}
function mkMap(id, lat = 17, lon = 85, z = 5) {
  if (typeof L === "undefined") { $("#" + id).innerHTML = `<p class="warn">Map library could not load (are you offline?). Data tables below still work.</p>`; return null; }
  const m = L.map(id).setView([lat, lon], z);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 12, attribution: "&copy; OpenStreetMap contributors" }).addTo(m);
  maps.push(m); return m;
}
const COL = { LOW: "#2e9e5b", MODERATE: "#d9b200", HIGH: "#e8820c", "VERY HIGH": "#d6352b", CRITICAL: "#6b1d6e" };
function drawStorm(m, c) {
  if (!m) return;
  const h = c.tracking.history || [], f = c.forecast.steps, last = h[h.length - 1];
  L.polyline(h.map(p => [p.lat, p.lon]), { color: "#0e6ba8", weight: 4 }).addTo(m).bindTooltip("Observed track (" + esc(last.data_class) + ")");
  h.forEach(p => L.circleMarker([p.lat, p.lon], { radius: 3, color: "#0e6ba8" }).addTo(m).bindTooltip(`${esc(p.time)}<br>${num(p.wind_kt)} kt`));
  const path = [[last.lat, last.lon], ...f.map(s => [s.lat, s.lon])];
  L.polyline(path, { color: "#d6352b", weight: 3, dashArray: "8 6" }).addTo(m).bindTooltip("Forecast median track (uncertain)");
  f.forEach(s => {
    L.circle([s.lat, s.lon], { radius: s.cone_radius_km * 1000, color: "#e8820c", weight: 1, fillOpacity: .12 }).addTo(m);
    L.circleMarker([s.lat, s.lon], { radius: 5, color: "#d6352b", fillOpacity: 1 }).addTo(m).bindTooltip(`+${s.lead_h} h: ${num(s.wind_kt)} kt (${num(s.wind_p10)}-${num(s.wind_p90)}), cone ${num(s.cone_radius_km)} km`);
  });
  L.marker([last.lat, last.lon]).addTo(m).bindPopup(`<b>Current centre</b><br>${num(last.wind_kt)} kt<br>${esc(last.time)}`);
}
function distMarkers(m, rows) {
  if (!m) return;
  rows.forEach(r => L.circleMarker([r.lat, r.lon], { radius: 6 + Math.min(r.score / 10, 8), color: "#222", weight: 1, fillColor: COL[r.risk_class], fillOpacity: .85 }).addTo(m)
    .bindPopup(`<b>${esc(r.district)}</b>, ${esc(r.state)}<br>${esc(r.risk_class)} (score ${num(r.score, 1)})<br>P(footprint) ${num(r.probability, 2)}<br>Impact window ${win(r.impact_window_h)}`));
}
const dataNote = `<div class="note">Observed track = blue solid. Forecast = red dashed median with orange uncertainty circles (90th percentile ensemble spread). A forecast is <b>never</b> a guaranteed path.</div>`;

// ---------- pages -----------------------------------------------------------------
const UPLOAD_CTA = `<div class="note"><b>Have satellite images?</b> Upload 1&ndash;8 images of the same region at different times in the <a href="#/upload"><b>Multi-Satellite Upload</b></a> page (sign-in required), then run the analysis. The storm shown on this page is the demo storm and does not change with uploaded images.</div>`;
async function pageOverview(v) {
  const o = await api("/api/overview" + q());
  if (o.error) { v.innerHTML = o.cyclone ? `<div class="card"><h2>Executive Overview</h2><p>${esc(o.error)}</p></div>` : NO_DATA; return; }
  setBanner(o.cyclone);
  const c = o.current, lf = o.landfall, pop = o.population_in_likely_footprint_districts;
  const demoCtl = o.cyclone.is_demo && can("meteorologist") ? `<div class="card"><h3>Demo replay control</h3><p class="mut">Move the synthetic storm along its track; alerts re-evaluate automatically.</p>
    <input id="step" type="range" min="3" max="${o.demo_max_step}" value="${o.demo_step}" style="width:100%"><div class="row"><span id="stepv">Fix ${o.demo_step}</span><button class="btn sm" id="stepGo">Apply</button></div></div>` : "";
  v.innerHTML = `<h2>Executive Overview</h2>${UPLOAD_CTA}
  <div class="grid g4">
   <div class="card kpi"><span>System</span><b>${esc(o.cyclone.name)}</b><span>${esc(o.cyclone.data_label)}</span></div>
   <div class="card kpi"><span>Automated classification (unofficial)</span><b>${esc(c.classification)}</b><span>${num(c.wind_kt)} kt - ${num(c.pressure_hpa)} hPa (${esc(c.data_class)})</span></div>
   <div class="card kpi"><span>Movement</span><b>${esc(o.tracking.direction)} @ ${num(o.tracking.speed_kmh)} km/h</b><span>${num(o.tracking.distance_travelled_km)} km travelled</span></div>
   <div class="card kpi"><span>Possible landfall (proxy)</span><b>${esc(lf.region || "none in 48 h")}</b><span>${lf.window_h ? "in " + win(lf.window_h) + ", P=" + num(lf.p_landfall_within_48h, 2) : esc(lf.note || "")}</span></div>
   <div class="card kpi"><span>Active alerts</span><b>${o.active_alerts.length}</b><span>${o.active_alerts.filter(a => a.status === "PENDING_APPROVAL").length} awaiting approval</span></div>
   <div class="card kpi"><span>Population in likely-footprint districts</span><b>${num(pop.value)}</b><span>district totals - upper bound, not an impact estimate</span></div></div>
  <div class="grid g2" style="margin-top:14px">
   <div class="card"><h3>Highest-risk districts</h3>${table([["District", r => esc(r.district) + ", " + esc(r.state)], ["Risk", r => rk(r.risk_class)], ["Score", r => num(r.score, 1)], ["ETA window", r => win(r.impact_window_h)], ["Wind", r => num(r.wind_exposure_kt) + " kt"]], o.high_risk_districts)}</div>
   <div class="card"><h3>Active alerts</h3>${table([["Level", a => lv(a.level)], ["District", a => esc(a.district)], ["Status", a => st(a.status)], ["Source", a => esc(a.source)], ["Expires", a => esc(a.expiry_time)]], o.active_alerts)}</div>
   <div class="card"><h3>Forecast summary</h3>${table([["Lead", s => "+" + s.lead_h + " h"], ["Position", s => num(s.lat, 2) + "N " + num(s.lon, 2) + "E"], ["Wind (p10-p90)", s => `${num(s.wind_kt)} (${num(s.wind_p10)}-${num(s.wind_p90)}) kt`], ["Category", s => esc(s.category)], ["Cone", s => num(s.cone_radius_km) + " km"]], o.forecast_summary)}</div>
   ${demoCtl}</div><p class="mut">${esc(o.disclaimer)} Latest data time: ${esc(o.now)}.</p>`;
  const sl = $("#step", v);
  if (sl) { sl.oninput = () => $("#stepv").textContent = "Fix " + sl.value; $("#stepGo").onclick = async () => { await api("/api/demo/step", { body: { step: +sl.value } }); route(); }; }
}

async function pageMonitor(v) {
  const id = await activeId(); if (!id) { v.innerHTML = NO_DATA; return; }
  const c = await api("/api/cyclone/" + encodeURIComponent(id));
  if (c.error) { v.innerHTML = `<div class="card">${esc(c.error)}</div>`; return; }
  setBanner(c.cyclone);
  const h = c.tracking.history, t = c.tracking, labels = h.map(p => p.time.slice(5, 13));
  v.innerHTML = `<h2>Live Cyclone Monitoring</h2>${UPLOAD_CTA}${dataNote}<div id="map" class="map"></div>
  <div class="grid g2" style="margin-top:14px"><div class="card"><h3>Movement</h3><ul class="clean"><li>Origin (earliest fix): ${num(t.origin.lat, 2)}N ${num(t.origin.lon, 2)}E at ${esc(t.origin.time)}</li>
   <li>Current: ${num(t.current.lat, 2)}N ${num(t.current.lon, 2)}E</li><li>Direction ${esc(t.direction)} (${num(t.direction_deg)}&deg;), speed ${num(t.speed_kmh)} km/h</li>
   <li>Distance travelled ${num(t.distance_travelled_km)} km; wind change 6 h ${num(t.wind_change_6h_kt, 1)} kt; pressure change 6 h ${num(t.pressure_change_6h_hpa, 1)} hPa</li>
   <li>Forecast direction (24 h): ${esc(c.forecast.movement.direction)}; intensity change 24 h: ${num(c.forecast.intensity_change_24h_kt)} kt</li></ul>
   <div class="note">Satellite imagery: not integrated live. Register for Bhoonidhi/MOSDAC access and upload rasters in Administration &rarr; Datasets.</div></div>
   <div class="card">${lineChart("Max sustained wind", [{ name: "wind", values: h.map(p => p.wind_kt), color: "#d6352b" }], labels, "kt")}
   ${lineChart("Central pressure (derived in demo mode)", [{ name: "pressure", values: h.map(p => p.pressure_hpa), color: "#0e6ba8" }], labels, "hPa")}</div></div>`;
  const m = mkMap("map", t.current.lat + 1, t.current.lon, 6); drawStorm(m, c);
}

async function pageDetect(v) {
  const id = await activeId(); if (!id) { v.innerHTML = NO_DATA; return; }
  const c = await api("/api/cyclone/" + encodeURIComponent(id));
  if (c.error) { v.innerHTML = `<div class="card">${esc(c.error)}</div>`; return; }
  setBanner(c.cyclone);
  const d = c.detection, f = c.forecast, h = c.tracking.history;
  const src = await api("/api/sources");
  v.innerHTML = `<h2>Cyclone Detection &amp; Prediction</h2><div class="grid g2">
  <div class="card"><h3>Detection (automated, rule-based)</h3><p>${d.detected ? "<b>System detected</b>" : "No system detected"}: <b>${esc(d.classification)}</b> ${st("confidence " + num(d.confidence, 2))}</p>
   <p><b>Evidence</b></p><ul class="clean">${d.evidence.map(e => `<li>${esc(e)}</li>`).join("")}</ul>
   <p><b>Missing / unreliable variables:</b> ${d.missing_variables.length ? esc(d.missing_variables.join(", ")) : "none"}</p>
   <div class="warn">${esc(d.note)} This is <b>not</b> an official IMD classification. Classification uses the IMD wind bands (3-min wind); historical winds are IMD values where available, otherwise converted from other agencies (approximate).</div></div>
  <div class="card"><h3>Intensity trend</h3>${lineChart("Wind: observed", [{ name: "observed", values: h.map(p => p.wind_kt), color: "#0e6ba8" }, { name: "forecast median", values: [...h.map(() => null), ...f.steps.map(s => s.wind_kt)], color: "#d6352b", dash: 1 }], [...h.map(p => p.time.slice(5, 13)), ...f.steps.map(s => "+" + s.lead_h + "h")], "kt")}</div></div>
  <div class="card" style="margin-top:14px"><h3>Track &amp; intensity forecast <span class="badge st">EXPERIMENTAL</span></h3><div class="warn">${esc(f.forecast_class || "")}. Held-out test errors: ${(f.validation && f.validation.leads || []).filter(l => [24, 48, 72].includes(l.lead_h)).map(l => `+${l.lead_h} h: ${num(l.test_track_error_km)} km`).join(", ")} (official IMD: about 72 / 112 / 156 km). Use IMD/RSMC advisories for decisions.</div>${table([["Lead", s => "+" + s.lead_h + " h"], ["Latitude", s => num(s.lat, 2)], ["Longitude", s => num(s.lon, 2)], ["Wind kt (p10-p90)", s => s.wind_validated ? `${num(s.wind_kt)} (${num(s.wind_p10)}-${num(s.wind_p90)})` : `<span class="mut">${num(s.wind_kt)} - no validated skill</span>`], ["Category", s => s.category ? esc(s.category) : '<span class="mut">not validated</span>'] , ["Uncertainty cone", s => num(s.cone_radius_km) + " km"]], f.steps)}
   <p class="mut">Model: ${esc(f.model)} - training data: <b>${esc(f.training_data)}</b> - issued from observation at ${esc(f.issued_at)}. Not supported by this model: ${f.unsupported_leads_h.join(", ")} h (shown only when an official feed provides them).</p>
   <ul class="clean">${f.limitations.map(l => `<li>${esc(l)}</li>`).join("")}</ul><p class="mut">${esc(f.cone_note)}</p>
   <p>Official forecast comparison: ${esc(c.official_forecast_comparison.note)}</p></div>
  <div class="grid g2" style="margin-top:14px"><div class="card"><h3>Data sources &amp; quality</h3>${table([["Source", s => esc(s.name)], ["Class", s => st(s.data_class)], ["Configured", s => s.configured ? '<span class="ok">yes</span>' : '<span class="err">no</span>'], ["Note", s => esc(s.note)]], src)}</div>
  <div class="card"><h3>Experimental: satellite cold-cloud detection</h3><p class="mut">Upload a cyclone-centred IR brightness-temperature array (.npy, Kelvin). Threshold-based, not a trained model.</p>
   ${can("meteorologist") ? `<input type="file" id="npy" accept=".npy"><button class="btn sm" id="npyGo">Analyse</button><pre id="npyOut">-</pre>` : `<p class="mut">Sign in as a meteorologist to use this.</p>`}</div></div>`;
  const b = $("#npyGo", v);
  if (b) b.onclick = async () => { const f = $("#npy").files[0]; if (!f) return; const fd = new FormData(); fd.append("file", f); try { $("#npyOut").textContent = JSON.stringify(await api("/api/detect/cloud", { body: fd }), null, 2); } catch (e) { $("#npyOut").textContent = e.message; } };
}

async function pageLocation(v) {
  const locs = await api("/api/locations");
  v.innerHTML = `<h2>Location-Based Risk</h2><div class="grid g2"><div class="card"><h3>Find my risk</h3>
   <p class="mut">Your location is used only for this calculation and is <b>not stored</b>. You can decline and choose manually.</p>
   <button class="btn" id="gps">Use my current location</button>
   <h3 style="margin-top:14px">Or choose manually</h3>
   <label>District<select id="dsel"><option value="">-- select --</option>${locs.map(l => `<option>${esc(l.district)}</option>`).join("")}</select></label>
   <div class="row"><label>Latitude<input id="lat" type="number" step="any"></label><label>Longitude<input id="lon" type="number" step="any"></label></div>
   <button class="btn ghost" id="manual">Check risk</button><label class="inline"><input type="checkbox" id="lw"> include modelled local weather (Open-Meteo)</label><p id="locMsg" class="err"></p></div>
   <div class="card" id="locOut"><p class="mut">Results appear here.</p></div></div>
  <div class="card" style="margin-top:14px"><h3>Get warnings (opt-in)</h3><form id="regForm" class="grid g2">
   <div><label>Name<input name="name" maxlength="80"></label><label>District<select name="district" required>${locs.map(l => `<option>${esc(l.district)}</option>`).join("")}</select></label>
   <label>Language<select name="language"><option value="en">English</option><option value="hi">Hindi</option><option value="or">Odia</option><option value="bn">Bengali</option><option value="te">Telugu</option><option value="ta">Tamil</option></select></label></div>
   <div><label>Email<input name="email" type="email"></label><label>Phone (E.164, e.g. +919876543210)<input name="phone"></label>
   <div class="row">${["sms", "whatsapp", "email", "in_app", "browser"].map(c => `<label class="inline"><input type="checkbox" name="ch" value="${c}"> ${c}</label>`).join("")}</div></div>
   <div style="grid-column:1/-1"><label class="inline"><input type="checkbox" name="consent"> I consent to receive cyclone warnings for this district on the channels selected, and I can unsubscribe any time. My exact location is not stored.</label>
   <button class="btn">Register</button> <span id="regMsg"></span></div></form>
   <div class="note">Messaging runs in <b>TEST mode</b> unless an administrator enables live sending. Test warnings are never sent to real residents.</div></div>`;
  const show = async body => {
    $("#locMsg").textContent = "";
    try {
      const r = await api("/api/location/risk", { body: { ...body, cyclone_id: cid || undefined, include_local_weather: $("#lw").checked } });
      setBanner(r.cyclone); const d = r.district_risk, lc = r.local_conditions;
      $("#locOut").innerHTML = `<h3>${esc(r.location.district || "Outside covered districts")} ${r.location.state ? ", " + esc(r.location.state) : ""}</h3>
       <ul class="clean"><li>Distance to cyclone centre: <b>${num(r.distance_to_centre_km)} km</b></li><li>Closest forecast approach: ${num(r.closest_forecast_approach_km)} km</li>
       <li>Probability inside hazard footprint: <b>${num(r.probability_in_hazard_footprint, 2)}</b></li><li>Expected impact window: ${win(r.impact_window_h)}</li></ul>
       ${d ? `<p>District risk: ${rk(d.risk_class)} (score ${num(d.score, 1)}) &mdash; current ${rk(d.current_risk)}</p><p><b>Recommended preparation</b></p><ul class="clean">${d.actions.map(a => `<li>${esc(a)}</li>`).join("")}</ul>` : `<p class="mut">${esc(r.location.note || "")}</p>`}
       ${lc ? `<p><b>Modelled local conditions</b> (${esc(lc.source)}, ${esc(lc.quality)}): <pre>${esc(JSON.stringify(lc.variables, null, 1))}</pre></p>` : ""}
       <div class="warn">${esc(r.method)} ${esc(r.disclaimer)}</div>`;
      if (d && "Notification" in window && Notification.permission === "default") $("#locOut").insertAdjacentHTML("beforeend", `<button class="btn ghost" id="bn">Enable browser notifications</button>`);
      const bn = $("#bn"); if (bn) bn.onclick = async () => { if (await Notification.requestPermission() === "granted") new Notification("VayuDrishti", { body: `Browser alerts enabled for ${d.district}.` }); };
    } catch (e) { $("#locMsg").textContent = e.message; }
  };
  $("#gps").onclick = () => {
    if (!navigator.geolocation) { $("#locMsg").textContent = "Geolocation not supported - use manual selection."; return; }
    navigator.geolocation.getCurrentPosition(p => show({ lat: p.coords.latitude, lon: p.coords.longitude }),
      e => $("#locMsg").textContent = "Location permission denied or unavailable (" + e.message + "). Please choose a district or enter coordinates manually.", { timeout: 10000 });
  };
  $("#manual").onclick = () => { const d = $("#dsel").value, la = $("#lat").value, lo = $("#lon").value; if (d) show({ district: d }); else if (la && lo) show({ lat: +la, lon: +lo }); else $("#locMsg").textContent = "Select a district or enter latitude and longitude."; };
  $("#regForm").onsubmit = async e => {
    e.preventDefault(); const f = e.target, fd = new FormData(f);
    try { const r = await api("/api/notifications/register", { body: { name: fd.get("name"), district: fd.get("district"), language: fd.get("language"), email: fd.get("email"), phone: fd.get("phone"), channels: fd.getAll("ch"), consent: f.consent.checked } }); $("#regMsg").innerHTML = `<span class="ok">Registered (#${r.registration_id}).</span>`; }
    catch (er) { $("#regMsg").innerHTML = `<span class="err">${esc(er.message)}</span>`; }
  };
}

async function pageDistricts(v) {
  const r = await api("/api/risk/districts" + q());
  if (r.error) { v.innerHTML = r.cyclone ? `<div class="card">${esc(r.error)}</div>` : NO_DATA; return; }
  setBanner(r.cyclone);
  const rows = r.districts;
  v.innerHTML = `<h2>District Risk Assessment</h2><div id="map" class="map sm"></div>
  <div class="note"><b>Transparent score</b> = 100 &times; P(footprint) &times; (w<sub>wind</sub>&middot;severity + w<sub>rain</sub>&middot;rain proxy + w<sub>surge</sub>&middot;surge proxy + w<sub>pop</sub>&middot;population exposure). Rainfall and surge are <b>modelled proxies</b>, not forecasts; districts are centroid points. Click a row for the breakdown.</div>
  <div class="card" style="margin-top:10px">${table([["District", x => `<b>${esc(x.district)}</b><br><span class="mut">${esc(x.state)}</span>`], ["Current", x => rk(x.current_risk)], ["Forecast", x => rk(x.forecast_risk)], ["Score", x => num(x.score, 1)], ["P(hit)", x => num(x.probability, 2)], ["Impact window", x => win(x.impact_window_h)], ["Wind", x => num(x.wind_exposure_kt) + " kt"], ["Rain idx", x => num(x.rainfall_index, 2)], ["Surge idx", x => num(x.surge_index, 2)], ["Proximity", x => num(x.proximity_km) + " km"], ["District pop.", x => num(x.population)], ["Shelters", x => `${x.shelters} / cap ${num(x.shelter_capacity)} <span class="mut">(${esc(x.shelter_data_class || "n/a")})</span>`]], rows, true)}</div><div id="detail"></div>`;
  const m = mkMap("map", 18, 85.5, 5); distMarkers(m, rows);
  $("tbody", v).onclick = e => {
    const tr = e.target.closest("tr"); if (!tr) return; const x = rows[+tr.dataset.i], b = x.breakdown;
    $("#detail").innerHTML = `<div class="card" style="margin-top:10px"><h3>${esc(x.district)} - score breakdown</h3><ul class="clean">${Object.entries(b).map(([k, val]) => `<li>${esc(k)}: ${num(val, 1)} points <span class="mut">(${esc(x.basis[k] || x.basis.population)})</span></li>`).join("")}</ul>
     <p><b>Recommended preparation</b></p><ul class="clean">${x.actions.map(a => `<li>${esc(a)}</li>`).join("")}</ul><p class="mut">Critical infrastructure: ${esc(x.critical_infrastructure_note)}</p></div>`;
  };
}

async function pageAlerts(v) {
  const status = $("#fstat", v) ? $("#fstat").value : "active";
  const list = await api("/api/alerts?status=" + status + (cid ? "&cyclone_id=" + encodeURIComponent(cid) : ""));
  const mgr = can("disaster_manager");
  v.innerHTML = `<h2>Alerts &amp; Notifications</h2><div class="note">Model-generated alerts are <b>unofficial</b> and need human approval before any message is sent. <b>Official alerts always take precedence</b> and supersede model alerts at the same or lower level.</div>
  <div class="row"><label class="inline">Show <select id="fstat"><option value="active">active</option><option value="">all (history)</option><option>EXPIRED</option><option>CANCELLED</option><option>SUPERSEDED</option></select></label></div>
  <div class="card">${table([["ID", a => esc(a.id)], ["Level", a => lv(a.level)], ["District", a => esc(a.district) + ", " + esc(a.state)], ["Source", a => esc(a.source)], ["Status", a => st(a.status)], ["v", a => a.version], ["Issued", a => esc(a.issue_time)], ["Expires", a => esc(a.expiry_time)]], list, true)}</div><div id="adetail"></div>
  ${mgr ? `<div class="grid g2" style="margin-top:14px"><div class="card"><h3>Record an OFFICIAL alert</h3><form id="offForm"><label>District<input name="district" required></label><label>State<input name="state"></label>
   <label>Level<select name="level">${["INFORMATION", "WATCH", "WARNING", "SEVERE WARNING", "EMERGENCY"].map(l => `<option>${l}</option>`).join("")}</select></label>
   <label>Official source / bulletin reference<textarea name="text" required minlength="5"></textarea></label><button class="btn">Record</button> <span id="offMsg"></span></form></div>
   <div class="card"><h3>Delivery log (no personal data shown)</h3><div id="nlog">Loading&hellip;</div><div class="row" style="margin-top:8px"><button class="btn sm ghost" id="retry">Retry failed</button></div></div></div>` : `<p class="mut" style="margin-top:12px">Sign in as a disaster manager to approve, cancel, override or dispatch alerts.</p>`}
  <div class="card" style="margin-top:14px"><h3>Message templates (preview)</h3><div id="tpl"></div><p class="warn">Translations are machine-drafted - have native speakers and your SDMA review them before real use.</p></div>`;
  $("#fstat").value = status; $("#fstat").onchange = () => pageAlerts(v);
  $("tbody", v).onclick = async e => {
    const tr = e.target.closest("tr"); if (!tr || !list[+tr.dataset.i]) return; const a = await api("/api/alerts/" + list[+tr.dataset.i].id), p = a.payload;
    $("#adetail").innerHTML = `<div class="card" style="margin-top:10px"><h3>${esc(a.id)} ${lv(a.level)} ${st(a.status)}</h3>
     <ul class="clean"><li>Region: ${esc(a.district)}, ${esc(a.state)} | Cyclone: ${esc(p.cyclone ? p.cyclone.name : "-")}</li><li>Source: ${esc(p.source)}</li>
     <li>Hazards: ${esc((p.expected_hazards || []).join("; ") || "-")}</li><li>Impact window: ${win(p.impact_window_h)} | Confidence: ${esc(JSON.stringify(p.confidence || {}))}</li>
     <li>Limitations: ${esc((p.limitations || []).join(" "))}</li>${p.exceeds_official ? "<li class='err'>Model level exceeds the official level - needs meteorologist review.</li>" : ""}</ul>
     <p><b>Recommended public actions</b></p><ul class="clean">${(p.recommended_actions || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>
     <p><b>History</b></p>${table([["Time", x => esc(x.ts)], ["Event", x => esc(x.event)], ["Level", x => esc(x.level)], ["By", x => esc(x.actor)], ["Detail", x => esc(x.detail)]], a.events)}
     ${mgr ? `<div class="row" style="margin-top:8px"><button class="btn sm" data-a="approve">Approve</button><button class="btn sm danger" data-a="cancel">Cancel</button>
      <select id="ovl">${["INFORMATION", "WATCH", "WARNING", "SEVERE WARNING", "EMERGENCY"].map(l => `<option>${l}</option>`).join("")}</select><button class="btn sm ghost" data-a="override">Override level</button>
      <button class="btn sm ghost" data-a="dispatch">Dispatch to registered public</button><button class="btn sm ghost" data-a="auth">Send to authorities</button></div><p id="amsg"></p>` : ""}</div>`;
    $("#adetail").onclick = async ev => {
      const act = ev.target.dataset.a; if (!act) return; const msg = $("#amsg");
      try {
        let r;
        if (act === "dispatch") r = await api("/api/notifications/dispatch", { body: { alert_id: a.id } });
        else if (act === "auth") r = await api("/api/authorities/dispatch", { body: { alert_id: a.id } });
        else if (act === "override") { const reason = prompt("Reason for override (recorded in audit log):"); if (!reason) return; r = await api(`/api/alerts/${a.id}/override`, { body: { level: $("#ovl").value, reason } }); }
        else if (act === "cancel") { const reason = prompt("Reason for cancelling:") || ""; r = await api(`/api/alerts/${a.id}/cancel`, { body: { reason } }); }
        else r = await api(`/api/alerts/${a.id}/approve`, { method: "POST" });
        msg.innerHTML = `<span class="ok">${esc(JSON.stringify(r))}</span>`; setTimeout(() => pageAlerts(v), 900);
      } catch (er) { msg.innerHTML = `<span class="err">${esc(er.message)}</span>`; }
    };
  };
  const t = await api("/api/messages/templates?level=WARNING&district=Puri&hours=24&cyclone=Cyclone%20X");
  $("#tpl").innerHTML = Object.entries(t).map(([k, s]) => `<p><b>${esc(k)}</b>: ${esc(s)}</p>`).join("");
  if (mgr) {
    $("#nlog").innerHTML = table([["Alert", n => esc(n.alert_id) + " v" + n.alert_version], ["To", n => esc(n.recipient_type)], ["Channel", n => esc(n.channel)], ["Lang", n => esc(n.language)], ["Status", n => st(n.status)], ["Tries", n => n.attempts], ["Detail", n => esc(n.detail)]], (await api("/api/notifications")).slice(0, 40));
    $("#retry").onclick = async () => { await api("/api/notifications/retry", { method: "POST" }); pageAlerts(v); };
    $("#offForm").onsubmit = async e => { e.preventDefault(); const f = Object.fromEntries(new FormData(e.target)); try { await api("/api/alerts/official", { body: f }); pageAlerts(v); } catch (er) { $("#offMsg").innerHTML = `<span class="err">${esc(er.message)}</span>`; } };
  }
}

async function pageRelief(v) {
  const p = await api("/api/relief/plan" + q()), sh = await api("/api/relief/shelters");
  setBanner(p.cyclone); const mgr = can("disaster_manager");
  v.innerHTML = `<h2>Relief Management</h2><div class="warn"><b>Decision support only.</b> All evacuation and relief decisions must be reviewed by authorised personnel. Population figures are district totals (upper bound). Needs use <i>planning assumptions</i> (editable in Administration) - replace with official SOP values. ${p.data_notes.map(esc).join(" ")}</div>
  <div class="grid g2"><div class="card"><h3>Supply availability</h3>${table([["Resource", s => esc(s[0])], ["Available", s => num(s[1].available) + " " + esc(s[1].unit || "")], ["Total need", s => num(s[1].total_need)], ["Allocated", s => num(s[1].allocated)]], Object.entries(p.supply_summary))}
   ${mgr ? `<form id="supForm" class="row" style="margin-top:8px"><select name="name"><option>drinking_water</option><option>food</option><option>rescue_teams</option></select><input name="available" type="number" min="0" step="any" placeholder="available" required><button class="btn sm">Set</button></form>` : ""}
   <p class="mut">${esc(p.method)}</p></div>
  <div class="card"><h3>Shelters (${sh.length})</h3>${mgr ? `<form id="shForm" class="row"><input name="district" placeholder="district" required><input name="name" placeholder="shelter name" required><input name="capacity" type="number" min="1" placeholder="capacity" required><button class="btn sm">Add</button></form>` : ""}
   <div style="max-height:240px;overflow:auto">${table([["District", s => esc(s.district)], ["Name", s => esc(s.name)], ["Capacity", s => num(s.capacity)], ["Data", s => st(s.data_class)]], sh)}</div></div></div>
  <div class="card" style="margin-top:14px"><h3>Evacuation priorities &amp; allocation</h3>${table([["District", d => esc(d.district)], ["Risk", d => rk(d.risk_class)], ["ETA", d => num(d.eta_hours) + " h"], ["District pop.", d => num(d.population_district_total)], ["Planning evac. target", d => num(d.planning_evacuation_target)], ["Shelter cap.", d => num(d.shelter_capacity)], ["Shelter gap", d => d.shelter_gap > 0 ? `<span class="err">${num(d.shelter_gap)}</span>` : "0"], ["Water alloc/need (L)", d => `${num(d.allocation.drinking_water)} / ${num(d.needs.drinking_water)}`], ["Food (kg)", d => `${num(d.allocation.food)} / ${num(d.needs.food)}`], ["Rescue teams", d => `${num(d.allocation.rescue_teams)} / ${num(d.needs.rescue_teams)}`]], p.districts)}
  <p class="mut">Not available without datasets: medical facilities, critical infrastructure, rescue-team rosters.</p></div>`;
  const sf = $("#supForm"); if (sf) sf.onsubmit = async e => { e.preventDefault(); const f = new FormData(sf); await api("/api/relief/supplies", { body: { name: f.get("name"), available: +f.get("available") } }); pageRelief(v); };
  const hf = $("#shForm"); if (hf) hf.onsubmit = async e => { e.preventDefault(); const f = Object.fromEntries(new FormData(hf)); f.capacity = +f.capacity; try { await api("/api/relief/shelters", { body: f }); pageRelief(v); } catch (er) { alert(er.message); } };
}

async function pageAnalytics(v) {
  const [b, s] = await Promise.all([api("/api/analytics/backtest"), api("/api/analytics/summary")]);
  const bars = (arr, k) => { const mx = Math.max(1, ...arr.map(x => x.n)); return arr.map(x => `<div class="row"><span style="width:170px">${esc(x[k])}</span><div class="bar" style="flex:1"><i style="width:${100 * x.n / mx}%;background:#0e6ba8"></i></div><b>${x.n}</b></div>`).join("") || '<span class="mut">none</span>'; };
  v.innerHTML = `<h2>Analytics &amp; Reports</h2><div class="card"><h3>Model evaluation (held-out test period, real IBTrACS data)</h3>
   ${b.error ? `<p class="err">${esc(b.error)}</p>` : `<div class="${b.synthetic ? "warn" : "note"}">${esc(b.warning)}</div><p class="mut">Data: ${esc(b.training_data)} | train storms ${b.n_train_storms}, test storms ${b.n_test_storms}, ${b.n_cases} forecast cases | ${esc(b.split)}</p>
   ${table([["Lead", r => "+" + r.lead_h + " h"], ["Track error: model, km (95% CI)", r => `${num(r.track_err_km_model, 0)} (${num(r.track_err_km_model_ci95[0], 0)}-${num(r.track_err_km_model_ci95[1], 0)})`], ["Constant-velocity baseline (km)", r => num(r.track_err_km_const_velocity, 0)], ["Skill vs baseline", r => `${num(r.track_skill_vs_cv_pct, 1)}% ${r.track_skill_validated ? '<span class="ok">validated</span>' : '<span class="err">not validated</span>'}`], ["Cone 90% (km) / share of test cases inside", r => `${num(r.cone_p90_km)} / ${num(100 * r.cone_coverage_p90_test)}%`], ["Wind MAE: model vs persistence (kt)", r => `${num(r.wind_mae_kt_model, 1)} vs ${num(r.wind_mae_kt_persistence, 1)} ${r.wind_skill_validated ? '<span class="ok">validated</span>' : '<span class="err">no skill</span>'}`], ["IMD class right: model / persistence", r => `${num(100 * r.imd_class_accuracy_model)}% / ${num(100 * r.imd_class_accuracy_persistence)}%`]], b.results)}
   ${b.official_reference ? `<div class="warn"><b>Reality check - official IMD forecast errors</b> (RSMC New Delhi, 2019-23 average): track 72 / 112 / 156 km and wind 7 / 10 / 14 kt at 24 / 48 / 72 h (2024: 66 / 84 / 116 km). VayuDrishti's statistical model is clearly less accurate. ${esc(b.official_reference.caveat)} <a href="${esc(b.official_reference.url)}" target="_blank" rel="noopener">Source</a>.</div>` : ""}
   <details><summary>Method, selection and limitations</summary><p class="mut">Model type chosen by season-blocked cross-validation on the development period (selected: <b>${esc(b.model_type)}</b>, version ${esc(b.model_version)}); the held-out period was evaluated once. Intervals are storm-cluster bootstrap. A lead time is shown in the forecast only if it beats the baseline with a CI that excludes zero.</p><ul class="clean">${(b.limitations || []).map(l => `<li>${esc(l)}</li>`).join("")}</ul><p class="mut">${esc(b.wind_source_note || "")}</p></details>`}</div>
  <div class="grid g2" style="margin-top:14px"><div class="card"><h3>Alerts by level</h3>${bars(s.alerts_by_level, "level")}<h3 style="margin-top:12px">Alerts by status</h3>${bars(s.alerts_by_status, "status")}</div>
  <div class="card"><h3>Notification delivery</h3>${bars(s.notifications_by_status, "status")}<h3 style="margin-top:12px">Data quality: observations by class</h3>${bars(s.observations_by_class, "data_class")}<h3 style="margin-top:12px">by quality flag</h3>${bars(s.observations_by_quality, "quality")}</div></div>
  <div class="card" style="margin-top:14px"><h3>Cyclone systems on record</h3>${(() => { const cols = [["ID", c => esc(c.id)], ["Name", c => esc(c.name)], ["Class", c => st(c.data_class)], ["Status", c => esc(c.status)]], all = [...s.cyclones].sort((a, b) => String(b.id).localeCompare(String(a.id))); return `<p class="mut">${all.length} systems on record (${all.filter(c => c.data_class === "historical").length} historical IBTrACS).</p>` + table(cols, all.slice(0, 15)) + (all.length > 15 ? `<details><summary>Show all ${all.length}</summary>${table(cols, all.slice(15))}</details>` : ""); })()}
  <p class="mut">Comparison with official forecasts and observed outcomes appears once an official feed or verified datasets are loaded.</p></div>`;
}

async function pageAdmin(v) {
  const admin = role() === "admin";
  const [sys, ds] = await Promise.all([admin ? api("/api/admin/system") : null, api("/api/datasets")]);
  const set = admin ? await api("/api/admin/settings") : null;
  v.innerHTML = `<h2>Administration &amp; Configuration</h2>
  ${admin ? `<div class="grid g2"><div class="card"><h3>System health</h3><ul class="clean"><li>Demo mode: ${sys.demo_mode} | Notify mode: <b>${esc(sys.notify_mode)}</b></li>${Object.entries(sys.counts).map(([k, n]) => `<li>${esc(k)}: ${n}</li>`).join("")}</ul>${sys.warnings.map(w => `<div class="warn">${esc(w)}</div>`).join("")}
   <button class="btn sm ghost" id="ibt">Import IBTrACS (data/raw) &amp; retrain</button> <span id="ibtMsg"></span></div>
   <div class="card"><h3>Alert thresholds &amp; risk settings</h3><form id="setForm">
   ${["wind", "rain", "surge", "population"].map(k => `<label>Risk weight: ${k}<input name="w_${k}" type="number" step="0.01" min="0" max="1" value="${set.risk_weights[k]}"></label>`).join("")}
   ${["CRITICAL", "VERY HIGH", "HIGH", "MODERATE"].map(k => `<label>Min score for ${k}<input name="t_${k}" type="number" value="${set.risk_class_thresholds[k]}"></label>`).join("")}
   ${Object.keys(set.alert_rules).map(k => `<label>${k}<input name="r_${k}" type="number" value="${set.alert_rules[k]}"></label>`).join("")}
   <label class="inline"><input type="checkbox" name="live" ${set.notify_live_enabled ? "checked" : ""}> Enable LIVE public messaging (also needs VD_NOTIFY_MODE=live and provider credentials)</label>
   <label class="inline"><input type="checkbox" name="auth" ${set.authority_send_enabled ? "checked" : ""}> Enable LIVE sending to authorities</label>
   <label>Planning assumptions (JSON)<textarea name="pa" rows="6">${esc(JSON.stringify(set.planning_assumptions, null, 1))}</textarea></label>
   <button class="btn">Save</button> <span id="setMsg"></span></form></div></div>` : ""}
  <div class="card" style="margin-top:14px"><h3>Datasets</h3><p class="mut">CSV, Excel, GeoJSON, JSON, .npy rasters are validated; NetCDF/GRIB/GeoTIFF are stored but not processed in this build.</p>
   <form id="upForm" class="row"><input type="file" name="file" required><button class="btn sm">Upload &amp; validate</button></form><pre id="upOut" style="display:none"></pre>
   ${table([["ID", d => d.id], ["File", d => esc(d.filename)], ["Kind", d => esc(d.kind)], ["Status", d => st(d.status)], ["By", d => esc(d.uploaded_by)], ["When", d => esc(d.uploaded_at)], ["", d => d.kind === "track_or_points" && d.status.startsWith("VALID") ? `<button class="btn sm ghost" data-imp="${d.id}">Import as track</button>` : ""]], ds)}</div>
  ${admin ? `<div class="grid g2" style="margin-top:14px"><div class="card"><h3>Users &amp; roles</h3><div id="users"></div></div><div class="card"><h3>Public registrations (personal data - admin only)</h3><div id="regs"></div></div></div>
  <div class="card" style="margin-top:14px"><h3>Audit log</h3><div id="audit" style="max-height:300px;overflow:auto"></div></div>` : ""}`;
  $("#upForm").onsubmit = async e => { e.preventDefault(); const o = $("#upOut"); o.style.display = "block"; try { const r = await api("/api/datasets/upload", { body: new FormData(e.target) }); o.textContent = JSON.stringify(r.report, null, 1); setTimeout(() => pageAdmin(v), 1500); } catch (er) { o.textContent = er.message; } };
  v.onclick = async e => { const id = e.target.dataset.imp; if (!id) return; const cy = prompt("Cyclone ID for this dataset (e.g. BIPARJOY-2023):"); if (!cy) return; const u = prompt("Wind unit in the file: kt, kmh, ms or mph", "kt"); try { alert(JSON.stringify(await api(`/api/datasets/${id}/import`, { body: { cyclone_id: cy, name: cy, data_class: "historical", wind_unit: u } }))); await loadCyclones(); } catch (er) { alert(er.message); } };
  if (!admin) return;
  $("#ibt").onclick = async () => { $("#ibtMsg").textContent = "working…"; try { $("#ibtMsg").textContent = JSON.stringify(await api("/api/admin/import-ibtracs", { body: { limit_storms: 0 } })); await loadCyclones(); } catch (er) { $("#ibtMsg").innerHTML = `<span class="err">${esc(er.message)}</span>`; } };
  $("#setForm").onsubmit = async e => {
    e.preventDefault(); const f = new FormData(e.target), g = p => Object.fromEntries([...f].filter(([k]) => k.startsWith(p)).map(([k, x]) => [k.slice(p.length).replace(/_/g, p === "t_" ? " " : "_"), +x]));
    try { const pa = JSON.parse(f.get("pa")); await api("/api/admin/settings", { method: "PUT", body: { risk_weights: g("w_"), risk_class_thresholds: g("t_"), alert_rules: g("r_"), notify_live_enabled: f.has("live"), authority_send_enabled: f.has("auth"), planning_assumptions: pa } }); $("#setMsg").innerHTML = '<span class="ok">Saved.</span>'; } catch (er) { $("#setMsg").innerHTML = `<span class="err">${esc(er.message)}</span>`; }
  };
  const users = await api("/api/admin/users");
  $("#users").innerHTML = table([["Email", u => esc(u.email)], ["Role", u => `<select data-uid="${u.id}">${["admin", "meteorologist", "disaster_manager", "user"].map(r => `<option ${r === u.role ? "selected" : ""}>${r}</option>`).join("")}</select>`]], users);
  $("#users").onchange = async e => { if (e.target.dataset.uid) await api(`/api/admin/users/${e.target.dataset.uid}/role`, { method: "PUT", body: { role: e.target.value } }); };
  $("#regs").innerHTML = table([["Name", r => esc(r.name)], ["District", r => esc(r.district)], ["Channels", r => esc(r.channels)], ["Lang", r => esc(r.language)], ["Consent", r => esc(r.consent_at)], ["Active", r => r.active ? "yes" : "no"]], await api("/api/admin/registrations"));
  $("#audit").innerHTML = table([["Time", a => esc(a.ts)], ["Actor", a => esc(a.actor)], ["Action", a => esc(a.action)], ["Detail", a => esc(a.detail)]], await api("/api/admin/audit"));
}

// ---------- auth + boot ------------------------------------------------------------
function logout(rerender = true) { token = null; user = null; store.del("vd_token"); store.del("vd_user"); if (rerender) route(); else nav(); }
$("#loginBtn").onclick = () => user ? logout() : $("#authDlg").showModal();
$("#closeAuth").onclick = () => $("#authDlg").close();
async function doAuth(path) {
  const f = $("#loginForm"), email = f.email.value, password = f.password.value;
  try {
    if (path === "register") await api("/api/auth/register", { body: { email, password, name: email.split("@")[0] } });
    const r = await api("/api/auth/login", { body: { email, password } });
    token = r.token; user = r.user; store.set("vd_token", token); store.set("vd_user", JSON.stringify(user));
    $("#authDlg").close(); f.reset(); $("#authMsg").textContent = ""; route();
  } catch (e) { $("#authMsg").textContent = e.message; }
}
$("#loginForm").onsubmit = e => { e.preventDefault(); doAuth("login"); };
$("#regBtn").onclick = () => doAuth("register");
$("#cycSel").onchange = e => { cid = e.target.value; store.set("vd_cid", cid); route(); };
window.addEventListener("hashchange", route);
loadCyclones().catch(() => { }).finally(route);


/* ================= Multi-Satellite Upload Center (Phase 2) ================= */
const VCLS = { READY: "ok", READY_WITH_WARNINGS: "ok", READY_SINGLE: "ok", NEEDS_INPUT: "warn", NOT_COMPARABLE: "err", NOT_USABLE: "err", EMPTY: "mut" };
const SRC_LABEL = { file: "from file", filename: "from file name", user: "entered by you" };
let upSid = store.get("vd_sid") || null;

function xhrUpload(url, fd, onProgress) {
  return new Promise((res, rej) => {
    const x = new XMLHttpRequest();
    x.open("POST", url); if (token) x.setRequestHeader("Authorization", "Bearer " + token);
    x.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total);
    x.onload = () => { if (x.status === 401) { logout(false); $("#authDlg").showModal(); return rej(new Error("Your sign-in expired. Please sign in again, then upload.")); } let d = null; try { d = JSON.parse(x.responseText); } catch { } (x.status < 300 || (d && d.rejected)) ? res(d) : rej(new Error((d && d.error) || x.statusText)); };
    x.onerror = () => rej(new Error("network error")); x.send(fd);
  });
}
async function thumbUrl(sid, iid) {
  try { const r = await fetch(`/api/sessions/${sid}/images/${iid}/thumbnail`, { headers: { Authorization: "Bearer " + token } }); if (!r.ok) return ""; return URL.createObjectURL(await r.blob()); } catch { return ""; }
}

async function pageUpload(v) {
  const canEdit = can("meteorologist");
  let s = null;
  if (upSid) { try { s = await api("/api/sessions/" + upSid); } catch { upSid = null; store.del("vd_sid"); } }
  if (!s && canEdit) { s = await api("/api/sessions", { body: { title: "Analysis " + new Date().toISOString().slice(0, 16) } }); upSid = s.id; store.set("vd_sid", s.id); }
  if (!s) { v.innerHTML = `<div class="card"><h2>Multi-Satellite Upload</h2><p class="mut">No analysis session yet. A meteorologist must create one.</p></div>`; return; }
  const imgs = s.images, val = s.validation || {}, byId = Object.fromEntries(imgs.map(i => [i.id, i]));
  const order = (val.chronological_order || []).map(id => byId[id]).filter(Boolean);
  const nm = id => esc((byId[id] || {}).original_name || id);
  const metaRows = i => { const m = i.metadata, sr = i.metadata_sources; const row = (k, label, f) => `<tr><td>${label}</td><td>${m[k] != null && m[k] !== "" ? esc(f ? f(m[k]) : m[k]) : '<span class="warn-t">missing</span>'}</td><td class="mut">${sr[k] ? SRC_LABEL[sr[k]] : ""}</td></tr>`; const b = x => Number(x).toFixed(3);
    return row("timestamp_utc", "Observation time (UTC)") + row("satellite", "Satellite") + row("sensor", "Sensor") + row("channel", "Channel", c => c + (m.channel_class ? ` (${m.channel_class.replace("_", " ")})` : "")) +
      row("lat_min", "Lat min", b) + row("lat_max", "Lat max", b) + row("lon_min", "Lon min", b) + row("lon_max", "Lon max", b) + row("crs", "CRS") +
      `<tr><td>Size / type</td><td>${i.width}&times;${i.height}, ${i.bands} band(s), ${esc(i.dtype)}, ${esc(i.format.toUpperCase())}</td><td class="mut">from file</td></tr>` +
      `<tr><td>Calibration</td><td>${esc((m.radiometric_calibration || "").replace(/_/g, " "))}</td><td class="mut"></td></tr>`; };
  const card = i => `<div class="card imgcard" data-iid="${esc(i.id)}"><div class="row" style="justify-content:space-between"><b>${esc(i.original_name)}</b>${canEdit ? `<button class="btn sm danger" data-rm="${esc(i.id)}">Remove</button>` : ""}</div>
    <img class="thumb" alt="preview of ${esc(i.original_name)}" data-thumb="${esc(i.id)}"><table><tbody>${metaRows(i)}</tbody></table>
    ${i.notes.map(n => `<div class="note">${esc(n)}</div>`).join("")}
    ${i.metadata.ocr_centre_latlon ? `<div class="note">${i.metadata.dataset_event_name ? "Dataset event candidate: " + esc(i.metadata.dataset_event_name) + " · " : ""}Centre: ${esc(i.metadata.ocr_centre_latlon.join(", "))} (source annotation; unverified)${i.metadata.ocr_storm_id ? " · " + esc(i.metadata.ocr_storm_id) : ""}${i.metadata.ocr_displayed_wind_kt != null ? " · displayed " + esc(i.metadata.ocr_displayed_wind_kt) + " kt" : ""}</div>` : ""}
    ${canEdit ? `<button class="btn sm ghost" type="button" data-autometa="${esc(i.id)}">Auto-detect image labels</button> <span class="mut" data-automsg="${esc(i.id)}"></span><details><summary>Review / correct metadata</summary><form class="metaForm" data-iid="${esc(i.id)}">
      <label>Observation time<input name="ts" type="datetime-local" value="${esc((i.metadata.timestamp_utc || "").slice(0, 16))}"></label>
      <label>Time zone of the value above<select name="tz"><option value="Z">UTC</option><option value="+05:30">IST (UTC+05:30)</option></select></label>
      <label>Channel<select name="channel"><option value="">-- unknown --</option>${["VIS", "SWIR", "MIR", "WV", "IR1", "IR2", "M15"].map(c => `<option ${i.metadata.channel === c ? "selected" : ""}>${c}</option>`).join("")}</select></label>
      <label>Satellite<input name="satellite" value="${esc(i.metadata.satellite || "")}" placeholder="e.g. INSAT-3DR"></label>
      <label>Sensor<input name="sensor" value="${esc(i.metadata.sensor || "")}" placeholder="e.g. IMAGER / VIIRS"></label>
      <div class="row">${["lat_min", "lat_max", "lon_min", "lon_max"].map(k => `<label>${k.replace("_", " ")}<input name="${k}" type="number" step="any" value="${i.metadata[k] ?? ""}"></label>`).join("")}</div>
      <fieldset class="cropBox"><legend>Crop (remove margins, header text, colour legend)</legend>
        <p class="mut">Current: ${i.metadata.crop ? "x " + i.metadata.crop[0] + "&ndash;" + i.metadata.crop[2] + ", y " + i.metadata.crop[1] + "&ndash;" + i.metadata.crop[3] + " px (the original file is kept)" : "none (full image analysed)"}. Image is ${i.width} &times; ${i.height} px. <b>Lat/lon bounds below must describe the cropped area.</b></p>
        <div class="row">${["x0", "y0", "x1", "y1"].map((k, n) => `<label>${k}<input name="crop_${k}" type="number" min="0" step="1" value="${i.metadata.crop ? i.metadata.crop[n] : ""}"></label>`).join("")}</div>
        <button type="button" class="btn sm ghost" data-detect="${esc(i.id)}">Detect margins automatically</button>
        <label class="inline"><input type="checkbox" name="crop_clear"><span>Remove crop</span></label>
        <div class="mut" data-cropmsg></div><img data-croppreview alt="crop preview" style="display:none;max-width:260px;margin-top:6px;border:1px solid #ccc"></fieldset>
      <button class="btn sm">Save</button> <span class="err" data-msg></span></form></details>` : ""}</div>`;
  const issues = (val.issues || []).filter(x => x.level !== "info"), infos = (val.issues || []).filter(x => x.level === "info");
  const ico = { error: "&#10060;", needs_input: "&#9998;", warning: "&#9888;" };
  v.innerHTML = `<h2>Multi-Satellite Analysis Center &mdash; Upload &amp; Validation</h2>
  <div class="note"><b>Uploaded user data.</b> Everything here is labelled <code>uploaded_user_data</code>. Images are checked for comparability before any analysis; nothing is assumed silently. Scope: India / North Indian Ocean. Supported: JPG, PNG, TIFF/GeoTIFF. HDF5/NetCDF satellite products need product-specific decoding; export calibrated bands to GeoTIFF first. Use "Auto-detect image labels" to read visible timestamps, satellite/channel labels and annotated centre coordinates where legible.</div>
  <div class="grid g2"><div class="card"><h3>1. Add images (${imgs.length}/${s.limits.max_images})</h3>
    ${canEdit ? `<div id="drop" class="drop" tabindex="0">Drag &amp; drop 1&ndash;${s.limits.max_images} satellite images here, or <label class="inline" style="display:inline"><u>choose files</u><input type="file" id="pick" multiple accept=".jpg,.jpeg,.png,.tif,.tiff,image/*" style="display:none"></label></div>
    <div class="bar" id="prog" style="display:none;margin-top:8px"><i style="width:0;background:var(--accent)"></i></div><p id="upMsg" class="mut"></p>` : `<p class="mut">View only (your role cannot upload).</p>`}
    <p class="mut">1 image: individual analysis &middot; 2: comparison &middot; 3: temporal &middot; 4+: advanced. Upload images of the <b>same region</b> at different times, same channel.</p></div>
  <div class="card"><h3>2. Validation report</h3><p class="${VCLS[val.verdict] || ""}"><b>${esc((val.verdict || "EMPTY").replace(/_/g, " "))}</b> &mdash; ${esc(val.message || "")}</p>
    ${issues.length ? `<ul class="clean">${issues.map(x => `<li>${ico[x.level] || ""} ${x.image_id ? `<b>${nm(x.image_id)}:</b> ` : ""}${esc(x.message)}</li>`).join("")}</ul>` : ""}
    ${infos.length ? `<details><summary>${infos.length} note(s)</summary><ul class="clean">${infos.map(x => `<li>${x.image_id ? `<b>${nm(x.image_id)}:</b> ` : ""}${esc(x.message)}</li>`).join("")}</ul></details>` : ""}
    ${canEdit && imgs.length > 1 ? `<label class="inline"><input type="checkbox" id="same" ${val.flags && val.flags.assume_same_area ? "checked" : ""}><span>These images show the same area (use only if they have no georeferencing and equal pixel size). Recorded as "user-asserted".</span></label>` : ""}
    <button class="btn" id="goAnalyse" ${val.analysis_allowed && canEdit ? "" : "disabled"}>${val.analysis_allowed ? "Run analysis" : "Resolve the items above to enable analysis"}</button>
    <div class="bar" id="anProg" style="display:none;margin-top:8px"><i style="width:0;background:var(--accent)"></i></div><p id="anMsg" class="mut"></p>
    <div id="anPrev"></div></div></div>
  ${order.length > 1 ? `<div class="card" style="margin-top:14px"><h3>Chronological timeline</h3><div class="row">${order.map((i, k) => `${k ? `<span class="mut">&rarr; ${(((new Date(i.metadata.timestamp_utc) - new Date(order[k - 1].metadata.timestamp_utc)) / 36e5)).toFixed(2)} h &rarr;</span>` : ""}<span class="badge st">${esc(fmtT(i.metadata.timestamp_utc))}<br>${esc(i.metadata.channel || "?")}</span>`).join("")}</div></div>` : ""}
  ${(val.pairs || []).length ? `<div class="card" style="margin-top:14px"><h3>Pairwise comparability</h3>${table([["Pair", p => `${nm(p.a)} &harr; ${nm(p.b)}`], ["Comparable", p => p.comparable ? `<span class="ok">yes</span> ${st(p.level)}` : '<span class="err">no</span>'], ["Reason", p => esc(p.reasons.join("; ") || "channel, coverage and time are consistent")]], val.pairs)}</div>` : ""}
  <div class="grid g2" style="margin-top:14px">${imgs.map(card).join("") || '<div class="card mut">No images yet.</div>'}</div>
  ${canEdit ? `<p style="margin-top:12px"><button class="btn ghost" id="newSess">Start a new session</button> <button class="btn ghost danger" id="delSess">Delete this session &amp; files</button></p>` : ""}`;
  v.querySelectorAll("img[data-thumb]").forEach(async im => { im.src = await thumbUrl(s.id, im.dataset.thumb); });
  if (!canEdit) return;
  const send = async list => {
    const msg = $("#upMsg"), pr = $("#prog"); if (!list.length) return;
    const fd = new FormData(); [...list].forEach(f => fd.append("files", f)); pr.style.display = "flex"; msg.textContent = "Uploading…";
    try { const d = await xhrUpload(`/api/sessions/${s.id}/images`, fd, f => pr.firstChild.style.width = (f * 100) + "%");
      const rej = (d.rejected || []).map(r => `${r.name}: ${r.reason}`); await pageUpload(v);
      if (rej.length) $("#upMsg").innerHTML = `<span class="err">${rej.map(esc).join("<br>")}</span>`;
    } catch (e) { msg.innerHTML = `<span class="err">${esc(e.message)}</span>`; }
  };
  const drop = $("#drop");
  drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); }; drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); send(e.dataTransfer.files); };
  $("#pick").onchange = e => send(e.target.files);
  v.querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => { await api(`/api/sessions/${s.id}/images/${b.dataset.rm}`, { method: "DELETE" }); pageUpload(v); });
  v.querySelectorAll("[data-autometa]").forEach(b => b.onclick = async () => {
    const msg = v.querySelector(`[data-automsg="${b.dataset.autometa}"]`);
    b.disabled = true; msg.textContent = "Reading image labels…";
    try {
      const d = await api(`/api/sessions/${s.id}/images/${b.dataset.autometa}/auto-metadata`, { method: "POST" });
      await pageUpload(v);
      const o = d.ocr || {};
      const extracted = Object.keys(o.fields || {}).join(", ");
      msg.textContent = extracted ? `Detected: ${extracted}. Review the values.` : (o.notes || ["No metadata recognised; check filename/product label."])[0];
    } catch (er) { msg.textContent = er.message; b.disabled = false; }
  });
  v.querySelectorAll(".metaForm").forEach(f => f.onsubmit = async e => { e.preventDefault(); const fd = new FormData(f), body = {};
    if (fd.get("ts")) body.timestamp_utc = fd.get("ts") + ":00" + fd.get("tz");
    ["channel", "satellite", "sensor", "lat_min", "lat_max", "lon_min", "lon_max"].forEach(k => { if (fd.get(k) !== "" && fd.get(k) !== null) body[k] = fd.get(k); });
    const cr = ["x0", "y0", "x1", "y1"].map(k => fd.get("crop_" + k));
    if (fd.get("crop_clear")) body.crop = null; else if (cr.every(x => x !== "")) body.crop = cr.map(Number); else if (cr.some(x => x !== "")) { f.querySelector("[data-msg]").textContent = "Fill all four crop values (x0, y0, x1, y1) or leave them empty."; return; }
    try { await api(`/api/sessions/${s.id}/images/${f.dataset.iid}`, { method: "PATCH", body }); pageUpload(v); } catch (er) { f.querySelector("[data-msg]").textContent = er.message; } });
  v.querySelectorAll("[data-detect]").forEach(b => b.onclick = async () => {
    const f = b.closest("form"), msg = f.querySelector("[data-cropmsg]"), im = f.querySelector("[data-croppreview]"); msg.textContent = "Detecting…";
    try {
      const d = await api(`/api/sessions/${s.id}/images/${b.dataset.detect}/suggest-crop`);
      ["x0", "y0", "x1", "y1"].forEach((k, n) => f.elements["crop_" + k].value = d.crop[n]);
      msg.innerHTML = `<b>${d.found ? "Suggested crop filled in." : "No margins found."}</b> ${d.reasons.map(esc).join("; ")}. Check the preview, adjust if needed, then Save.`;
      const r = await fetch(`/api/sessions/${s.id}/images/${b.dataset.detect}/crop-preview?x0=${d.crop[0]}&y0=${d.crop[1]}&x1=${d.crop[2]}&y1=${d.crop[3]}`, { headers: { Authorization: "Bearer " + token } });
      if (r.ok) { im.src = URL.createObjectURL(await r.blob()); im.style.display = "block"; }
    } catch (er) { msg.textContent = er.message; }
  });
  const goA = $("#goAnalyse");
  if (goA) goA.onclick = async () => {
    const pr = $("#anProg"), msg = $("#anMsg"); goA.disabled = true; pr.style.display = "flex"; msg.textContent = "Queued…";
    try {
      const job = await api(`/api/sessions/${s.id}/analyze`, { method: "POST" });
      for (;;) {
        const d = await api(`/api/sessions/${s.id}/analyses/${job.id}`);
        pr.firstChild.style.width = Math.round((d.progress || 0) * 100) + "%"; msg.textContent = (d.stage || d.status) + "…";
        if (d.status === "DONE") { store.set("vd_rid", job.id); msg.innerHTML = `<span class="ok">Analysis complete in ${d.processing_s.toFixed(1)} s.</span> <a href="#/compare">Open comparison</a> &middot; <a href="#/temporal">Open temporal analysis</a> &middot; <a href="#/report"><b>Get full cyclone report</b></a>`; break; }
        if (d.status === "FAILED") { msg.innerHTML = `<span class="err">${esc(d.error || "analysis failed")}</span>`; break; }
        await new Promise(r => setTimeout(r, 700));
      }
    } catch (e) { msg.innerHTML = `<span class="err">${esc(e.message)}</span>`; }
    goA.disabled = false;
  };
  const same = $("#same"); if (same) same.onchange = async () => { await api("/api/sessions/" + s.id, { method: "PATCH", body: { assume_same_area: same.checked } }); pageUpload(v); };
  $("#newSess").onclick = () => { store.del("vd_sid"); upSid = null; pageUpload(v); };
  $("#delSess").onclick = async () => { if (!confirm("Delete this session and its uploaded files?")) return; await api("/api/sessions/" + s.id, { method: "DELETE" }); store.del("vd_sid"); upSid = null; pageUpload(v); };
}


// ---------- Phase 3: comparison and temporal analysis ----------------------------------
async function loadAnalysis() {
  const sid = store.get("vd_sid"); if (!sid) return null;
  let rid = store.get("vd_rid");
  let list = []; try { list = await api(`/api/sessions/${sid}/analyses`); } catch { return null; }
  if (!list.some(a => a.id === rid && a.status === "DONE")) { const d = list.find(a => a.status === "DONE"); rid = d ? d.id : null; }
  if (!rid) return null;
  const a = await api(`/api/sessions/${sid}/analyses/${rid}`);
  return { sid, rid, r: a.result, when: a.finished_at };
}
const fmtT = (t, name) => t ? t.replace("T", " ").replace("Z", " UTC") : "time unknown" + (name ? " (" + name + ")" : "");
const noAnalysis = v => { v.innerHTML = `<div class="card"><h2>No analysis yet</h2><p class="mut">Upload images and press <b>Run analysis</b> on the <a href="#/upload">Multi-Satellite Upload</a> page.</p></div>`; };
const STMT = r => (r.input_invalid && r.input_invalid.length ? `<div class="note" style="border-color:#b42318;background:#fef3f2"><b>This input is not suitable for structure analysis.</b> ${r.input_invalid.map(esc).join("; ")}. The numbers below are shown for transparency only; do not interpret them. Use a grey-scale IR image (cropped) or the calibrated data file.</div>` : "") + `<div class="note"><b>Read this first.</b> ${esc(r.statement)} <span class="mut">Method: ${esc(r.method)}. Data: ${esc(r.data_class)}. Classifier: ${esc(r.model_status.classifier)}.</span></div>`;
const artBlobs = {};
async function artUrl(sid, rid, name) {
  const k = `${rid}/${name}`; if (artBlobs[k]) return artBlobs[k];
  try { const r = await fetch(`/api/sessions/${sid}/analyses/${rid}/artifact/${name}`, { headers: { Authorization: "Bearer " + token } }); if (!r.ok) return ""; return artBlobs[k] = URL.createObjectURL(await r.blob()); } catch { return ""; }
}

async function pageCompare(v) {
  const A = await loadAnalysis(); if (!A) return noAnalysis(v);
  const r = A.r, n = r.per_image.length; let idx = 0, idx2 = Math.min(1, n - 1), layers = { base: true, mask: false, marks: true, change: false }, side = false, timer = null, z = 1, px = 0, py = 0;
  const lab = i => `${i + 1}. ${fmtT(r.per_image[i].time_utc, r.per_image[i].name)}`;
  v.innerHTML = `<h2>Image Comparison</h2>${STMT(r)}
  <div class="card"><div class="row" style="flex-wrap:wrap;gap:10px">
    <label>Image <select id="cmA">${r.per_image.map((p, i) => `<option value="${i}">${esc(lab(i))}</option>`).join("")}</select></label>
    <label id="cmBw" style="display:none">Compare with <select id="cmB">${r.per_image.map((p, i) => `<option value="${i}" ${i === idx2 ? "selected" : ""}>${esc(lab(i))}</option>`).join("")}</select></label>
    ${n > 1 ? `<label class="inline"><input type="checkbox" id="cmSide"><span>Side by side</span></label><button class="btn sm" id="cmPlay">&#9654; Play</button>` : ""}
    ${[["base", "Image"], ["mask", "Cloud / convection masks"], ["marks", "Detected clusters &amp; centre"], ["change", "Change vs previous"]].map(([k, t]) => `<label class="inline"><input type="checkbox" data-ly="${k}" ${layers[k] ? "checked" : ""}><span>${t}</span></label>`).join("")}
    <button class="btn sm ghost" id="cmReset">Reset zoom</button></div>
  <p class="mut">Scroll to zoom, drag to pan. Colour layers are analysis overlays on <b>${esc(r.grid.cloudiness_basis)}</b>; masks use ${esc(r.thresholds.kind)}.</p>
  <div id="cmWrap" class="row" style="gap:10px;align-items:flex-start"></div><div id="cmInfo" style="margin-top:10px"></div></div>`;
  const stack = async i => { const names = Object.keys(layers).filter(k => layers[k] && (k !== "change" || i > 0)).sort((a, b) => ["base", "mask", "change", "marks"].indexOf(a) - ["base", "mask", "change", "marks"].indexOf(b));
    const urls = await Promise.all(names.map(k => artUrl(A.sid, A.rid, `${k}_${i}.png`)));
    return `<div class="cmBox" style="position:relative;overflow:hidden;width:min(100%,480px);aspect-ratio:1;background:#111;border-radius:6px"><div class="cmInner" style="position:absolute;inset:0;transform-origin:0 0;transform:translate(${px}px,${py}px) scale(${z})">${urls.map((u, k) => `<img alt="${names[k]} layer for image ${i + 1}" src="${u}" style="position:absolute;inset:0;width:100%;height:100%;image-rendering:auto;${k && names[k] !== "marks" ? "opacity:.55" : ""}">`).join("")}</div><span class="badge st" style="position:absolute;left:6px;top:6px">${esc(lab(i))}</span></div>`; };
  const info = i => { const p = r.per_image[i], c = p.primary; return `<table><tbody><tr><td>Convective cover</td><td>${(p.convective_frac * 100).toFixed(1)}%</td><td>Clusters</td><td>${p.n_convective_clusters}</td></tr><tr><td>Image quality</td><td>${p.quality.score}</td><td>Issues</td><td>${esc(p.quality.issues.join("; ") || "none")}</td></tr></tbody></table>`; };
  const draw = async () => { const w = $("#cmWrap"); const parts = [await stack(idx)]; if (side && n > 1) parts.push(await stack(idx2)); w.innerHTML = parts.join(""); $("#cmInfo").innerHTML = info(idx);
    w.querySelectorAll(".cmBox").forEach(b => { b.onwheel = e => { e.preventDefault(); z = Math.min(8, Math.max(1, z * (e.deltaY < 0 ? 1.15 : 1 / 1.15))); if (z === 1) px = py = 0; apply(); };
      let d = null; b.onpointerdown = e => { d = [e.clientX - px, e.clientY - py]; b.setPointerCapture(e.pointerId); }; b.onpointermove = e => { if (d && z > 1) { px = e.clientX - d[0]; py = e.clientY - d[1]; apply(); } }; b.onpointerup = () => d = null; }); };
  const apply = () => document.querySelectorAll(".cmInner").forEach(e => e.style.transform = `translate(${px}px,${py}px) scale(${z})`);
  $("#cmA").onchange = e => { idx = +e.target.value; draw(); };
  const B = $("#cmB"); if (B) B.onchange = e => { idx2 = +e.target.value; draw(); };
  const S = $("#cmSide"); if (S) S.onchange = e => { side = e.target.checked; $("#cmBw").style.display = side ? "" : "none"; draw(); };
  const P = $("#cmPlay"); if (P) P.onclick = () => { if (timer) { clearInterval(timer); timer = null; P.innerHTML = "&#9654; Play"; return; } P.innerHTML = "&#9632; Stop";
    timer = setInterval(() => { if (!document.body.contains(P)) { clearInterval(timer); return; } idx = (idx + 1) % n; $("#cmA").value = idx; draw(); }, 900); };
  v.querySelectorAll("[data-ly]").forEach(c => c.onchange = () => { layers[c.dataset.ly] = c.checked; draw(); });
  $("#cmReset").onclick = () => { z = 1; px = py = 0; apply(); };
  draw();
}

async function pageTemporal(v) {
  const A = await loadAnalysis(); if (!A) return noAnalysis(v);
  const r = A.r, labels = r.per_image.map((p, i) => p.time_utc ? p.time_utc.slice(11, 16) : "img " + (i + 1)), unit = r.grid.km_per_px ? "km²" : "px";
  const kx = r.grid.km_per_px ? r.grid.km_per_px[0] * r.grid.km_per_px[1] : 1;
  const ser = (k, f = x => x) => [{ name: k, color: "#0e6ba8", values: r.series[k].map(x => x == null ? null : f(x)) }];
  const tr = k => { const t = r.trends[k]; return t && t.slope_per_h != null ? `${t.slope_per_h >= 0 ? "+" : ""}${t.slope_per_h.toFixed(3)}/h (${t.rel_pct_per_h.toFixed(0)}%/h), ${t.significant ? "statistically distinguishable from zero" : "<span class='mut'>not significant</span>"}` : "n/a"; };
  const m = r.movement, rot = r.rotation_evidence;
  v.innerHTML = `<h2>Temporal Analysis</h2>${STMT(r)}
  <div class="grid g3"><div class="card"><h3>Development assessment</h3><p><b>${esc(r.development)}</b></p><p class="mut">${r.evidence_consistency != null ? `Evidence consistency ${(r.evidence_consistency * 100).toFixed(0)}% &mdash; ${esc(r.evidence_consistency_note)}` : "Evidence consistency: not computed (needs at least 2 images)."}</p></div>
   <div class="card"><h3>Apparent movement</h3>${m && m.mean_speed != null && m.mean_bearing_deg != null ? `<p><b>${m.mean_speed.toFixed(0)} ${esc(m.unit)}</b> toward <b>${esc(m.direction)}</b> (${m.mean_bearing_deg.toFixed(0)}&deg;), reliable pairs ${esc(m.pairs_reliable)}</p><p class="mut">${esc(m.basis)}</p>` : `<p class="mut">No motion estimate (needs at least 2 images with known times).</p>`}</div>
   <div class="card"><h3>Rotation evidence</h3><p><b>${rot.possible_rotating_pattern ? "Possible rotating pattern" : "Not established"}</b></p><p class="mut">Spiral structure ${esc(rot.spiral_structure_in_images)} images; cyclonic apparent motion ${esc(rot.cyclonic_cloud_motion_in_pairs)} pairs. ${esc(rot.note)}</p></div></div>
  <div class="grid g2" style="margin-top:14px"><div class="card">${lineChart("Primary cluster area", ser("area", x => x * kx), labels, unit)}</div>
   <div class="card">${lineChart("Deep-convection area", ser("deep", x => x * kx), labels, unit)}</div>
   <div class="card">${lineChart("Spiral / curved-band coherence", ser("coh"), labels, "index 0-1")}</div>
   <div class="card">${lineChart("Axisymmetry of the cloud pattern", ser("sym"), labels, "index 0-1")}</div></div>
  <div class="card" style="margin-top:14px"><h3>Indicators</h3>${table([["Indicator", i => esc(i.name)], ["State", i => esc(i.state)], ["Trend", i => esc(i.slope && i.slope.slope_per_h != null ? i.slope.slope_per_h.toFixed(3) + " " + (i.unit || "") + " per hour" : "n/a")]], r.indicators)}
   <p class="mut">Trends need at least 4 images to be tested for significance; with fewer, none is claimed. Area trend: ${tr("area")}.</p></div>
  <div class="grid g2" style="margin-top:14px"><div class="card"><h3>Findings</h3><ul class="clean">${r.findings.map(f => `<li>${esc(f)}</li>`).join("")}</ul></div>
   <div class="card"><h3>Missing evidence &amp; warnings</h3><ul class="clean">${[...r.missing_evidence, ...r.warnings].map(f => `<li>${esc(f)}</li>`).join("") || "<li class='mut'>none</li>"}</ul>
   ${r.next_observation && r.next_observation.time_utc ? `<p class="mut">Suggested next observation: ${esc(fmtT(r.next_observation.time_utc))} (${esc(r.next_observation.basis)}). ${esc(r.next_observation.note)}</p>` : ""}</div></div>
  <div class="note" style="margin-top:14px">Next: <a href="#/report"><b>Match this image to the official cyclone record and generate the full report</b></a> (intensity from official data, 6&ndash;72 h forecast, district risk, alert drafts, PDF).</div>
  <details class="card" style="margin-top:14px"><summary>Limitations</summary><ul class="clean">${r.limitations.map(f => `<li>${esc(f)}</li>`).join("")}</ul></details>`;
}


// ---------- Cyclone report: image -> official record -> as-of forecast, risk, alert drafts, PDF -----------------
async function pageReport(v) {
  const A = await loadAnalysis(); if (!A) return noAnalysis(v);
  const r = A.r, n = r.per_image.length, last = n - 1, pi = r.per_image[last];
  const c = (pi.metadata && pi.metadata.ocr_centre_latlon) || (pi.primary && pi.primary.centre_latlon) || [];
  const ocrWind = pi.metadata && pi.metadata.ocr_displayed_wind_kt;
  v.innerHTML = `<h2>Cyclone Report</h2>${STMT(r)}
  <div class="card"><h3>1. Link the image to a cyclone</h3>
   <p class="mut">The picture alone cannot give a reliable wind speed, category or landfall time. This step looks for the official best-track record (IBTrACS) at the image time and place, so intensity comes from official data and the forecast starts from the real track history up to that time.</p>
   <div class="row" style="flex-wrap:wrap;gap:10px">
    <label>Image <select id="rpIdx">${r.per_image.map((p, i) => `<option value="${i}" ${i === last ? "selected" : ""}>${i + 1}. ${esc(fmtT(p.time_utc, p.name))}</option>`).join("")}</select></label>
    <label>Centre latitude <input id="rpLat" type="number" step="0.1" value="${c[0] != null ? c[0].toFixed(1) : ""}" placeholder="e.g. 20.3"></label>
    <label>Centre longitude <input id="rpLon" type="number" step="0.1" value="${c[1] != null ? c[1].toFixed(1) : ""}" placeholder="e.g. 88.8"></label>
    <label>Wind printed on the image, kt (optional) <input id="rpWind" type="number" step="1" value="${ocrWind != null ? esc(ocrWind) : ""}" placeholder="e.g. 52"></label>
    <button class="btn" id="rpFind">Find official record</button></div>
   <p class="mut">${pi.metadata && pi.metadata.ocr_centre_latlon ? "Centre prefilled from visible image annotation (OCR; unverified). Confirm against the source." : c.length ? "Centre prefilled from image pattern (heuristic; unverified)." : "No centre detected. The report cannot match a historical storm until a position is available."} A value read from the image header is stored as <b>source-provided reference</b>, not as verified truth.</p>
   <div id="rpCand"></div></div><div id="rpOut"></div>`;
  let body = null;
  const render = a => {
    if (a.error) { $("#rpOut").innerHTML = `<div class="card"><p class="err">${esc(a.error)}</p></div>`; return; }
    const o = a.official_record, f = a.forecast, lf = a.landfall;
    $("#rpOut").innerHTML = `<div class="note" style="margin-top:14px"><b>${esc(a.data_class)}.</b> As of ${esc(fmtT(a.as_of))}. Decision support only &mdash; not an official warning. <button class="btn sm" id="rpPdf">Download PDF</button></div>
    <div class="grid g3"><div class="card"><h3>Official intensity</h3><p style="font-size:1.4em"><b>${o.wind_kt != null ? o.wind_kt.toFixed(0) + " kt" : "n/a"}</b></p><p>${esc(o.category_by_wind || "")}</p><p class="mut">${esc(o.source)}; ${o.lat}N ${o.lon}E at ${esc(fmtT(o.time))}</p></div>
     <div class="card"><h3>Movement &amp; trend</h3><p><b>${esc(a.tracking.direction)}</b> at <b>${num(a.tracking.speed_kmh, 0)} km/h</b></p><p>Trend: <b>${esc(a.detection.trend || "n/a")}</b></p><p class="mut">${esc((a.detection.evidence || []).join("; "))}</p></div>
     <div class="card"><h3>Landfall (proxy)</h3><p><b>${esc(lf.region || "none estimated")}${lf.state ? ", " + esc(lf.state) : ""}</b></p><p>P(within 48 h) ${num(lf.p_landfall_within_48h, 2)}; window ${lf.window_h ? lf.window_h[0] + "&ndash;" + lf.window_h[1] + " h" : "n/a"}</p><p class="mut">${esc(lf.uncertainty || lf.note || "")}</p></div></div>
    <div class="card" style="margin-top:14px"><h3>Forecast &mdash; ${esc(f.forecast_class)}</h3><p class="mut">${esc(f.model)}. Unsupported leads (not shown): ${esc((f.unsupported_leads_h || []).join(", ") || "none")}.</p>
     ${table([["Lead", s => "+" + s.lead_h + " h"], ["Position", s => s.lat.toFixed(2) + "N " + s.lon.toFixed(2) + "E"], ["Wind kt (p10-p90)", s => s.wind_kt + " (" + s.wind_p10 + "&ndash;" + s.wind_p90 + ")"], ["Cone radius", s => s.cone_radius_km + " km"], ["Category", s => esc(s.category || "not validated at this lead")]], f.steps)}</div>
    <div class="card" style="margin-top:14px"><h3>District risk</h3>
     ${table([["District", d => esc(d.district + ", " + d.state)], ["Risk", d => esc(d.risk_class)], ["Score", d => d.score], ["ETA", d => d.eta_hours != null ? d.eta_hours + " h" : "n/a"], ["Footprint prob.", d => d.probability], ["Why", d => esc(Object.entries(d.breakdown || {}).map(([k, x]) => k + " " + x).join("; "))]], a.districts.slice(0, 12))}</div>
    <div class="card" style="margin-top:14px"><h3>Alert drafts &mdash; not sent, not stored</h3><p class="mut">${esc(a.alert_policy)}</p>
     ${a.alert_drafts.length ? table([["District", d => esc(d.district + ", " + d.state)], ["Draft level", d => esc(d.level)], ["Expected in", d => d.eta_hours != null ? d.eta_hours + " h" : "n/a"], ["Population (district total)", d => d.population.toLocaleString("en-IN")], ["Suggested preparedness actions", d => esc((d.actions || []).join("; "))]], a.alert_drafts) : "<p>No district meets the alert rules at this time.</p>"}
     <p><a href="#/alerts">Open Alerts &amp; Notifications</a> to create and approve a real alert.</p></div>
    <div class="card" style="margin-top:14px"><h3>What actually happened next (evaluation only)</h3><p class="mut">${esc(a.later_best_track_note)}</p>
     ${a.later_best_track.length ? table([["Time", t => esc(fmtT(t.time))], ["Position", t => t.lat + "N " + t.lon + "E"], ["Wind kt", t => t.wind_kt]], a.later_best_track) : "<p class='mut'>none</p>"}</div>
    <details class="card" style="margin-top:14px"><summary>Limitations</summary><ul class="clean">${a.limitations.map(x => `<li>${esc(x)}</li>`).join("")}</ul></details>`;
    $("#rpPdf").onclick = async () => {
      const rr = await fetch("/api/assessments/pdf", { method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!rr.ok) { alert("PDF failed"); return; }
      const u = URL.createObjectURL(await rr.blob()); const el = document.createElement("a"); el.href = u; el.download = "vayudrishti_assessment.pdf"; el.click();
    };
  };
  $("#rpFind").onclick = async () => {
    const idx = $("#rpIdx").value, lat = $("#rpLat").value, lon = $("#rpLon").value, box = $("#rpCand"); box.textContent = "Searching…";
    try {
      const q = lat !== "" && lon !== "" ? `&lat=${lat}&lon=${lon}` : "";
      const m = await api(`/api/sessions/${A.sid}/analyses/${A.rid}/matches?index=${idx}${q}`);
      if (!m.candidates.length) { box.innerHTML = `<p class="err">No official record found within 3 h and 400 km of ${m.lat.toFixed(1)}N ${m.lon.toFixed(1)}E at ${esc(fmtT(m.time_utc))}.</p><p class="mut">${esc(m.note)} Check the image time and the centre position.</p>`; return; }
      box.innerHTML = `<p class="mut">Centre used: ${m.lat.toFixed(1)}N ${m.lon.toFixed(1)}E (${esc(m.centre_source)}).</p>` + table([["Storm", c => esc(c.name + " " + c.season)], ["Record", c => esc(fmtT(c.record_time))], ["Official position", c => c.lat + "N " + c.lon + "E"], ["Wind", c => c.wind_kt != null ? c.wind_kt + " kt" : "n/a"], ["Distance from your centre", c => c.distance_km + " km"], ["", c => `<button class="btn sm" data-sid="${esc(c.sid)}">Generate full report</button>`]], m.candidates);
      box.querySelectorAll("[data-sid]").forEach(b => b.onclick = async () => {
        const w = $("#rpWind").value; $("#rpOut").innerHTML = `<p class="mut">Running forecast, district risk and alert rules…</p>`;
        body = { storm_id: b.dataset.sid, session_id: A.sid, analysis_id: A.rid, image_index: +idx, source_reference: w !== "" ? { wind_kt: +w, lat: m.lat, lon: m.lon, note: "typed from the image header; not verified" } : null };
        try { render(await api("/api/assessments", { method: "POST", body })); } catch (e) { $("#rpOut").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
      });
    } catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
  };
}
