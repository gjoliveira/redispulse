"use strict";

// The dashboard is served by the same FastAPI app, so the API is same-origin.
const api = async (path) => {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
};

const $ = (id) => document.getElementById(id);

// --- formatting -------------------------------------------------------------
const ms = (v) => (v == null ? "—" : Number(v).toFixed(1));
const clock = (t) => new Date(Number(t)).toLocaleTimeString();
const fInt = (v) => (v == null ? "—" : Math.round(v).toLocaleString());
const fPct = (v) => (v == null ? "—" : (v * 100).toFixed(1) + '<span class="unit">%</span>');
const fRps = (v) => (v == null ? "—" : Number(v).toFixed(2) + '<span class="unit">/s</span>');
const fMs = (v) => (v == null ? "—" : Math.round(v) + '<span class="unit">ms</span>');

// Count-up animation for a KPI value (eased).
function animateNumber(el, to, fmt) {
  if (to == null) { el.dataset.v = 0; el.innerHTML = fmt(null); return; }
  const from = Number(el.dataset.v || 0);
  const start = performance.now(), dur = 500;
  function step(now) {
    const t = Math.min((now - start) / dur, 1);
    const eased = 1 - Math.pow(1 - t, 3);
    el.innerHTML = fmt(from + (to - from) * eased);
    if (t < 1) requestAnimationFrame(step); else el.dataset.v = to;
  }
  requestAnimationFrame(step);
}

// --- health -----------------------------------------------------------------
async function loadHealth() {
  const el = $("health");
  try {
    const h = await api("/health");
    el.textContent = `redis · ${h.redis}`;
    el.className = "health ok";
  } catch {
    el.textContent = "redis · unavailable";
    el.className = "health down";
  }
}

// --- versions ---------------------------------------------------------------
async function loadVersions() {
  const models = await api("/models");
  const selects = [$("version"), $("cmp-a"), $("cmp-b")];
  selects.forEach((s) => (s.innerHTML = ""));

  const flat = [];
  for (const m of models) {
    const versions = await api(`/models/${m.model_id}/versions`);
    for (const s of selects) {
      const group = document.createElement("optgroup");
      group.label = `${m.name} (${m.model_id})`;
      for (const v of versions) {
        const opt = document.createElement("option");
        opt.value = v.version_id;
        opt.textContent = `${v.version_id} — ${v.version_label}` +
          (v.status === "archived" ? " (archived)" : "");
        group.appendChild(opt);
      }
      s.appendChild(group);
    }
    versions.forEach((v) => flat.push(v.version_id));
  }
  if (flat.length > 1) $("cmp-b").value = flat[1];
  return flat;
}

// --- metrics (KPIs + distribution bars) -------------------------------------
async function loadMetrics() {
  const version = $("version").value;
  const window = $("window").value;
  if (!version) return;

  const m = await api(`/versions/${version}/metrics?window=${window}`);

  animateNumber($("m-requests"), m.request_count, fInt);
  animateNumber($("m-throughput"), m.throughput_rps, fRps);
  animateNumber($("m-p95"), m.p95_latency_ms, fMs);

  const er = $("m-errorrate");
  animateNumber(er, m.error_rate, fPct);
  er.classList.toggle("warn", m.error_rate >= 0.05);
  er.classList.toggle("ok", m.error_rate < 0.05);

  renderBars({
    avg: m.average_latency_ms, p50: m.p50_latency_ms,
    p95: m.p95_latency_ms, p99: m.p99_latency_ms,
  });

  $("updated").textContent = "updated " + new Date().toLocaleTimeString();
}

function renderBars(values) {
  const rows = [["avg", values.avg], ["p50", values.p50], ["p95", values.p95], ["p99", values.p99]];
  const nums = rows.map((r) => r[1]).filter((v) => v != null);
  const container = $("latency-bars");
  if (nums.length === 0) { container.innerHTML = '<div class="empty">No events in this window.</div>'; return; }

  const max = Math.max(...nums);
  container.innerHTML = rows.map(([name, v]) => {
    const width = v == null ? 0 : (v / max) * 100;
    const accent = (name === "p95" || name === "p99") ? " accent" : "";
    return `<div class="bar-row">
      <span class="name">${name}</span>
      <div class="bar-track"><div class="bar-fill${accent}" style="width:${width}%"></div></div>
      <span class="num">${ms(v)}</span>
    </div>`;
  }).join("");
}

// --- latency timeline chart (SVG, from recent events) -----------------------
function drawTimeline(events) {
  const svg = $("chart");
  const W = 600, H = 190, L = 44, R = 12, T = 14, B = 26;
  const pts = events.slice().reverse().map((e) => ({
    t: Number(e.timestamp_ms), y: Number(e.latency_ms), err: e.status === "error",
  }));

  if (pts.length === 0) {
    svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" text-anchor="middle" class="axis">No recent events for this version</text>`;
    return;
  }

  const tMin = pts[0].t, tMax = pts[pts.length - 1].t, span = (tMax - tMin) || 1;
  const yMax = Math.max(...pts.map((p) => p.y)) * 1.15 || 1;
  const X = (t) => L + (t - tMin) / span * (W - L - R);
  const Y = (v) => H - B - (v / yMax) * (H - T - B);

  let grid = "";
  [0, yMax / 2, yMax].forEach((tk) => {
    const y = Y(tk);
    grid += `<line class="grid" x1="${L}" y1="${y.toFixed(1)}" x2="${W - R}" y2="${y.toFixed(1)}"/>`;
    grid += `<text class="axis" x="${L - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end">${Math.round(tk)}</text>`;
  });

  const line = pts.map((p, i) => `${i ? "L" : "M"}${X(p.t).toFixed(1)},${Y(p.y).toFixed(1)}`).join(" ");
  const area = `M${X(tMin).toFixed(1)},${H - B} ` +
    pts.map((p) => `L${X(p.t).toFixed(1)},${Y(p.y).toFixed(1)}`).join(" ") +
    ` L${X(tMax).toFixed(1)},${H - B} Z`;
  const dots = pts.map((p) =>
    `<circle class="pt${p.err ? " err" : ""}" cx="${X(p.t).toFixed(1)}" cy="${Y(p.y).toFixed(1)}" r="${p.err ? 3.5 : 2.4}"/>`
  ).join("");
  const xlab = `<text class="axis" x="${L}" y="${H - 8}">${clock(tMin)}</text>` +
    `<text class="axis" x="${W - R}" y="${H - 8}" text-anchor="end">${clock(tMax)}</text>`;

  svg.innerHTML =
    `<defs><linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
       <stop offset="0%" stop-color="#ff3b5c" stop-opacity="0.35"/>
       <stop offset="100%" stop-color="#ff3b5c" stop-opacity="0"/>
     </linearGradient></defs>
     ${grid}<path class="area" d="${area}"/><path class="line" d="${line}"/>${dots}${xlab}`;
}

// --- recent events + timeline share one fetch -------------------------------
async function loadActivity() {
  const version = $("version").value;
  if (!version) return;
  const events = await api(`/versions/${version}/events?limit=100`);
  drawTimeline(events);
  fillEvents(events.slice(0, 15));
}

function fillEvents(events) {
  const body = $("events").querySelector("tbody");
  if (events.length === 0) {
    body.innerHTML = '<tr><td colspan="5" class="empty">No recent events.</td></tr>';
    return;
  }
  body.innerHTML = events.map((e) => `<tr>
    <td>${e.request_id}</td>
    <td>${clock(e.timestamp_ms)}</td>
    <td>${ms(e.latency_ms)}</td>
    <td class="status-${e.status}">${e.status}</td>
    <td>${e.error_type || ""}</td>
  </tr>`).join("");
}

// --- compare ----------------------------------------------------------------
async function runCompare() {
  const a = $("cmp-a").value, b = $("cmp-b").value, window = $("window").value;
  if (!a || !b) return;
  const data = await api(`/compare?version_a=${a}&version_b=${b}&window=${window}`);
  const A = data.version_a, B = data.version_b;

  const score = (m) => [m.error_rate ?? 1, m.p95_latency_ms ?? Infinity];
  const [sa, sb] = [score(A.metrics), score(B.metrics)];
  const aBetter = sa[0] < sb[0] || (sa[0] === sb[0] && sa[1] < sb[1]);
  $("compare").innerHTML = column(A, aBetter) + column(B, !aBetter);
}

function column(side, better) {
  const m = side.metrics;
  const row = (label, value) => `<div class="row"><span>${label}</span><span>${value}</span></div>`;
  const pct = (v) => (v == null ? "—" : (v * 100).toFixed(1) + "%");
  return `<div class="compare-col${better ? " better" : ""}">
    <h3>${side.id}</h3>
    ${row("Requests", m.request_count)}
    ${row("Error rate", pct(m.error_rate))}
    ${row("Throughput", (m.throughput_rps ?? 0).toFixed(2) + " /s")}
    ${row("Avg latency", ms(m.average_latency_ms))}
    ${row("p50", ms(m.p50_latency_ms))}
    ${row("p95", ms(m.p95_latency_ms))}
    ${row("p99", ms(m.p99_latency_ms))}
  </div>`;
}

// --- error search -----------------------------------------------------------
async function searchErrors() {
  const kw = $("kw").value.trim();
  const body = $("errors").querySelector("tbody");
  if (!kw) { body.innerHTML = '<tr><td colspan="4" class="empty">Enter a keyword.</td></tr>'; return; }
  try {
    const hits = await api(`/errors?keyword=${encodeURIComponent(kw)}&limit=15`);
    if (hits.length === 0) { body.innerHTML = '<tr><td colspan="4" class="empty">No matches.</td></tr>'; return; }
    body.innerHTML = hits.map((e) => `<tr>
      <td>${e.request_id}</td><td>${e.version_id}</td>
      <td>${e.error_type || ""}</td><td>${e.error_message || ""}</td>
    </tr>`).join("");
  } catch {
    body.innerHTML = '<tr><td colspan="4" class="empty">Keyword must be a single word.</td></tr>';
  }
}

// --- wiring + live refresh --------------------------------------------------
let timer = null;

function setLive(on) {
  if (timer) { clearInterval(timer); timer = null; }
  $("livedot").classList.toggle("live", on);
  if (on) timer = setInterval(refreshAll, 5000);
}

async function refreshAll() {
  await Promise.all([loadMetrics(), loadActivity()]);
}

async function init() {
  await loadHealth();
  try {
    const versions = await loadVersions();
    if (versions.length) { await refreshAll(); await runCompare(); }
  } catch (e) { console.error(e); }

  $("version").addEventListener("change", refreshAll);
  $("window").addEventListener("change", () => { loadMetrics(); runCompare(); });
  $("refresh").addEventListener("click", refreshAll);
  $("autorefresh").addEventListener("change", (e) => setLive(e.target.checked));
  $("cmp-run").addEventListener("click", runCompare);
  $("kw-run").addEventListener("click", searchErrors);
  $("kw").addEventListener("keydown", (e) => { if (e.key === "Enter") searchErrors(); });
}

init();
