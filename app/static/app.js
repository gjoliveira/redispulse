"use strict";

// RedisPulse dashboard. Plain JS over the existing REST API (same origin).
//
// The current view, selected version and time window live in the URL hash
// (#/overview?w=15&v=<version>, #/investigate/<version>?w=15), so refreshes
// and reloads keep them. The overview's Recent activity chart and the
// Investigate view share the same selected version. All API data is inserted
// with textContent / DOM nodes, never as HTML, so event fields and error
// messages cannot inject markup.

const WINDOWS = [5, 15, 60];   // minutes, the windows the API accepts
const REFRESH_MS = 5000;
const EVENTS_LIMIT = 100;   // API maximum for the latest-events query

const state = {
  view: "overview",
  version: null,
  window: 15,
  sort: { key: "error_rate", asc: false },
  compareWith: null,
  eventFilter: "all",   // Recent events: "all" or "error"
};

let registry = [];          // [{version_id, version_label, status, model_id, model_name}]
let registryKey = "";
let busy = false;
let pending = false;
let lastRows = [];         // overview rows, re-sorted without refetching
let lastInvestigated = null;
let lastEvents = null;     // events last charted in Recent activity, redrawn on resize
let lastRefreshAt = 0;

// --- DOM helpers (safe: text is always a text node) -------------------------

const $ = (id) => document.getElementById(id);

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  setAttrs(el, attrs);
  el.append(...children.filter((c) => c != null).map(node));
  return el;
}

const SVG_NS = "http://www.w3.org/2000/svg";

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  setAttrs(el, attrs);
  el.append(...children.filter((c) => c != null).map(node));
  return el;
}

function setAttrs(el, attrs) {
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
}

const node = (c) => (c instanceof Node ? c : document.createTextNode(String(c)));

// A number followed by a smaller unit, e.g. "412 ms".
function withUnit(el, text, unit) {
  el.replaceChildren(text);
  if (unit && text !== "—") el.append(h("span", { class: "unit" }, unit));
}

// --- formatting -------------------------------------------------------------

const fInt = (v) => (v == null ? "—" : Math.round(v).toLocaleString());
const fPct = (v) => (v == null ? "—" : (v * 100).toFixed(1) + "%");
const fMs = (v) => (v == null ? "—" : Math.round(v).toLocaleString());
const fRps = (v) => (v == null ? "—" : Number(v).toFixed(2));
const fTime = (t) => new Date(Number(t)).toLocaleTimeString();
const enc = encodeURIComponent;

// Compact axis label: "850 ms", "1.6 s".
const fAxis = (v) => (v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`);

// "5 min", "15 min", "60 min"
const fWindow = (w) => `${w} min`;


// --- API --------------------------------------------------------------------

async function api(path) {
  const res = await fetch(path);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try { detail = (await res.json()).detail || detail; } catch { /* not JSON */ }
    const err = new Error(typeof detail === "string" ? detail : `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

async function loadRegistry() {
  const models = await api("/models");
  const lists = await Promise.all(
    models.map((m) => api(`/models/${enc(m.model_id)}/versions`))
  );
  const versions = [];
  models.forEach((m, i) => {
    for (const v of lists[i]) versions.push({ ...v, model_name: m.name });
  });
  versions.sort((a, b) =>
    a.model_id.localeCompare(b.model_id) || a.version_id.localeCompare(b.version_id));
  registry = versions;

  const key = versions.map((v) => `${v.version_id}:${v.version_label}:${v.status}`).join("|");
  if (key !== registryKey) {      // rebuild selects only when versions change
    registryKey = key;
    fillVersionSelect($("i-version"), state.version);
    fillVersionSelect($("a-version"), state.version);
    fillVersionSelect($("cmp-b"), state.compareWith);
  }
}

function fillVersionSelect(select, selected) {
  const groups = new Map();
  for (const v of registry) {
    if (!groups.has(v.model_id)) {
      groups.set(v.model_id, h("optgroup", { label: `${v.model_name} (${v.model_id})` }));
    }
    groups.get(v.model_id).append(h("option", { value: v.version_id },
      `${v.version_id} — ${v.version_label}${v.status === "archived" ? " (archived)" : ""}`));
  }
  select.replaceChildren(...groups.values());
  if (selected) select.value = selected;
}

const findVersion = (id) => registry.find((v) => v.version_id === id);
const metricsOf = (id) => api(`/versions/${enc(id)}/metrics?window=${state.window}`);
const eventsOf = (id) => api(`/versions/${enc(id)}/events?limit=${EVENTS_LIMIT}`);
// Recent events panel. "All" is the newest EVENTS_LIMIT events, which a busy
// version fills in seconds; "Errors" searches the whole window for failures.
const recentEventsOf = (id) => state.eventFilter === "error"
  ? api(`/events?${new URLSearchParams({
    version_id: id, start_ms: windowStart(), end_ms: Date.now(),
    status: "error", limit: EVENTS_LIMIT,
  })}`)
  : eventsOf(id);
const windowStart = () => Date.now() - state.window * 60_000;

// --- routing ----------------------------------------------------------------

function parseHash() {
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
  const [view, version] = path.split("/");
  const w = Number(new URLSearchParams(query).get("w"));

  state.window = WINDOWS.includes(w) ? w : state.window;
  state.view = view === "investigate" ? "investigate" : "overview";
  const selected = state.view === "investigate"
    ? version && decodeURIComponent(version)
    : new URLSearchParams(query).get("v");
  if (selected) state.version = selected;
}

function hashFor(view, version = state.version, w = state.window) {
  if (view === "investigate") return `#/investigate${version ? `/${enc(version)}` : ""}?w=${w}`;
  return `#/overview?w=${w}${version ? `&v=${enc(version)}` : ""}`;
}

// Select a version without leaving the current view (no hashchange event).
function selectVersion(id) {
  state.version = id;
  history.replaceState(null, "", hashFor(state.view, id));
  syncSelection();
  if (devPanel) renderDev();
}

// Show the selected version in every control that displays it.
function syncSelection() {
  const id = state.version;
  if (id) { $("i-version").value = id; $("a-version").value = id; }
  $("a-investigate").href = hashFor("investigate", id);
  $("tab-investigate").href = hashFor("investigate", id);
  $("tab-overview").href = hashFor("overview", id);
  document.querySelector(".back").href = hashFor("overview", id);
  for (const tr of $("versions-table").tBodies[0].rows) {
    const on = tr.dataset.version === id;
    tr.classList.toggle("selected", on);
    tr.setAttribute("aria-selected", on);
  }
}

// Keep the selection valid: if the selected version is gone (or none is
// selected yet), fall back to the first registered version.
function ensureSelection() {
  if (registry.length && !findVersion(state.version)) {
    state.version = registry[0].version_id;
    history.replaceState(null, "", hashFor(state.view, state.version));
  }
}

const navigate = (view, version) => { location.hash = hashFor(view, version); };

function render() {
  parseHash();

  if (state.view === "investigate" && !state.version && registry.length) {
    history.replaceState(null, "", hashFor("investigate", registry[0].version_id));
    parseHash();
  }

  $("view-overview").hidden = state.view !== "overview";
  $("view-investigate").hidden = state.view !== "investigate";
  $("tab-overview").classList.toggle("active", state.view === "overview");
  $("tab-investigate").classList.toggle("active", state.view === "investigate");
  for (const b of $("window").querySelectorAll("button")) {
    b.classList.toggle("active", Number(b.dataset.window) === state.window);
    b.setAttribute("aria-pressed", Number(b.dataset.window) === state.window);
  }
  syncSelection();

  refresh();
}

// --- refresh loop -----------------------------------------------------------

async function refresh() {
  if (busy) { pending = true; return; }   // never overlap requests
  busy = true;
  const status = $("status");
  try {
    if (state.view === "overview" || !registry.length) await loadRegistry();
    if (state.view === "overview") await refreshOverview();
    else await refreshInvestigate();
    lastRefreshAt = Date.now();
    status.textContent = `Updated ${new Date().toLocaleTimeString()}`;
    status.classList.remove("error");
    if (devPanel) renderDev();
  } catch (e) {
    console.error(e);
    let msg = "Update failed";
    try { await api("/health"); } catch { msg = "API or Redis unavailable"; }
    status.textContent = `${msg} — showing last data`;
    status.classList.add("error");
  } finally {
    busy = false;
    if (pending) { pending = false; refresh(); }
  }
}

let timer = null;
function setLive(on) {
  clearInterval(timer);
  timer = on ? setInterval(() => {
    if (!document.hidden && Date.now() - lastRefreshAt >= REFRESH_MS - 500) refresh();
  }, REFRESH_MS) : null;
}

// --- overview ---------------------------------------------------------------

async function refreshOverview() {
  ensureSelection();
  const w = state.window, selected = state.version;
  // One events request for the charted version, however many versions exist.
  const [metrics, events] = await Promise.all([
    Promise.all(registry.map((v) => metricsOf(v.version_id))),
    selected ? eventsOf(selected) : null,
  ]);
  if (state.view !== "overview" || w !== state.window) return;  // stale

  const rows = registry.map((v, i) => ({ ...v, ...metrics[i] }));

  // Totals from counts and latency sums, never from averaged averages.
  let requests = 0, errors = 0, latencySum = 0;
  for (const r of rows) {
    requests += r.request_count;
    errors += r.error_count;
    if (r.average_latency_ms != null) latencySum += r.average_latency_ms * r.request_count;
  }
  withUnit($("o-requests"), fInt(requests));
  $("o-throughput").textContent = `${fRps(requests / (w * 60))} req/s · last ${fWindow(w)}`;
  withUnit($("o-errorrate"), requests ? fPct(errors / requests) : "—");
  withUnit($("o-errors"), fInt(errors));
  withUnit($("o-latency"), requests ? fMs(latencySum / requests) : "—", "ms");

  lastRows = rows;
  renderVersionTable([...rows]);
  if (selected === state.version) renderActivity(events);
}

// Chart another version right away, without a full refresh.
async function loadActivity() {
  const id = state.version, w = state.window;
  try {
    const events = await eventsOf(id);
    if (id === state.version && w === state.window &&
        state.view === "overview") renderActivity(events);
  } catch (e) {
    console.error(e);
    $("activity").replaceChildren(h("p", { class: "empty" }, `Could not load events for ${id}.`));
  }
}

// One colour per model, in a fixed order (validated categorical palette,
// dark-mode steps, without the blue and red that the latency chart uses for
// successful and failed requests). Assigned by model ID order, never by table
// position, so sorting never repaints a model. Further models share a grey.
const MODEL_COLORS = ["#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef"];

function modelColor(modelId) {
  const ids = [...new Set(registry.map((v) => v.model_id))].sort();
  return MODEL_COLORS[ids.indexOf(modelId)] || "#7d8590";
}

function renderVersionTable(rows) {
  const { key, asc } = state.sort;
  const val = (r) => (key === "error_rate" && !r.request_count ? null : r[key]);

  // Rows stay grouped by model; the chosen column sorts within each group
  // (sorting by Model only reverses the group order).
  const models = [...new Set(rows.map((r) => r.model_id))].sort();
  if (key === "model_id" && !asc) models.reverse();
  const group = (r) => models.indexOf(r.model_id);

  rows.sort((a, b) => {
    if (group(a) !== group(b)) return group(a) - group(b);
    if (key === "model_id") return a.version_id.localeCompare(b.version_id);
    const x = val(a), y = val(b);
    if (x == null && y == null) return a.version_id.localeCompare(b.version_id);
    if (x == null) return 1;                 // empty values always last
    if (y == null) return -1;
    const c = typeof x === "string" ? x.localeCompare(y) : x - y;
    return (asc ? c : -c) || a.version_id.localeCompare(b.version_id);
  });

  for (const th of $("versions-table").querySelectorAll("th")) {
    th.classList.toggle("sorted", th.dataset.sort === key);
    th.classList.toggle("asc", th.dataset.sort === key && asc);
  }

  const body = $("versions-table").tBodies[0];
  if (!rows.length) {
    body.replaceChildren(h("tr", {}, h("td", { colspan: 6, class: "empty" },
      "No versions registered. Run python -m scripts.init_db.")));
    return;
  }
  body.replaceChildren(...rows.map((r, i) => {
    const pick = () => { if (r.version_id !== state.version) { selectVersion(r.version_id); loadActivity(); } };
    const groupStart = i > 0 && rows[i - 1].model_id !== r.model_id;
    return h("tr", {
      class: `clickable${groupStart ? " group-start" : ""}`, tabindex: 0, "data-version": r.version_id,
      style: `--model: ${modelColor(r.model_id)}`,   // palette value, not API data
      title: `Show ${r.version_id} in Recent activity`,
      onclick: pick, onkeydown: (e) => { if (e.key === "Enter") pick(); },
    },
      h("td", { class: "model-cell" }, h("span", { class: "model-dot", "aria-hidden": "true" }),
        r.model_name, h("span", { class: "label-muted" }, r.model_id)),
      h("td", {},
        h("span", { class: "version-id" }, r.version_id),
        h("span", { class: "label-muted" }, r.version_label),
        r.status === "archived" ? h("span", { class: "tag" }, "archived") : null),
      h("td", { class: "num" }, fInt(r.request_count)),
      h("td", { class: "num" }, r.request_count ? fPct(r.error_rate) : "—",
        r.request_count ? h("span", { class: "sub-num" }, ` (${fInt(r.error_count)})`) : null),
      h("td", { class: "num" }, fMs(r.average_latency_ms), r.average_latency_ms != null ? " ms" : ""),
      h("td", { class: "num" }, fMs(r.p95_latency_ms), r.p95_latency_ms != null ? " ms" : ""),
    );
  }));
  syncSelection();
}

// --- recent activity: latency of the selected version's latest events ------

// One chart for the selected version, whatever the number of versions. It
// shows the latest events (at most EVENTS_LIMIT) that fall inside the window.
function renderActivity(events) {
  lastEvents = events;
  const container = $("activity");
  const v = findVersion(state.version);

  if (!v || !events) {
    container.replaceChildren(h("p", { class: "empty" },
      "No versions registered. Run python -m scripts.init_db."));
    return;
  }
  const since = windowStart();
  const recent = events.filter((e) => e.timestamp_ms >= since);
  if (!recent.length) {
    container.replaceChildren(h("p", { class: "empty" },
      `No requests for ${v.version_id} in the last ${fWindow(state.window)}. ` +
      "Start a replay: python -m scripts.ingest_events"));
    return;
  }

  const now = Date.now();
  const tMin = Math.min(...recent.map((e) => e.timestamp_ms));
  container.replaceChildren(latencyChart(recent, {
    tMin, tMax: now,
    yMax: Math.max(...recent.map((e) => e.latency_ms)),
    width: container.clientWidth || 1200, height: 260,
  }));
}

// Round time ticks: the smallest "nice" interval giving at most maxTicks,
// aligned to the local clock (so labels read 12:00, 12:15, ...).
function timeTicks(t0, t1, maxTicks) {
  const MIN = 60_000, HOUR = 60 * MIN;
  const intervals = [10_000, 15_000, 30_000, MIN, 2 * MIN, 5 * MIN, 10 * MIN, 15 * MIN,
    30 * MIN, HOUR, 2 * HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, 24 * HOUR];
  const every = intervals.find((i) => (t1 - t0) / i <= maxTicks) || 24 * HOUR;
  const offset = new Date(t0).getTimezoneOffset() * MIN;   // local alignment
  const ticks = [];
  for (let t = Math.ceil((t0 - offset) / every) * every + offset; t <= t1; t += every) {
    const d = new Date(t);
    const label = every >= 24 * HOUR
      ? d.toLocaleDateString([], { weekday: "short", day: "numeric" })
      : every < MIN
        ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
        : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    ticks.push({ t, label: every >= 6 * HOUR && d.getHours() === 0 && every < 24 * HOUR
      ? d.toLocaleDateString([], { weekday: "short", day: "numeric" }) : label });
  }
  return ticks;
}

// --- latency chart (one series: latency per request, failures marked) ------

// A round axis step (1, 2 or 5 × 10^n) close to the given raw step.
function niceStep(raw) {
  const p = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].map((m) => m * p).find((x) => x >= raw);
}

function latencyChart(events, { tMin, tMax, yMax, width, height }) {
  const L = 46, R = 10, T = 10, B = 18;
  const span = Math.max(tMax - tMin, 1);
  const step = niceStep((yMax || 1) / 3);
  const top = Math.ceil(((yMax || 1) * 1.05) / step) * step;
  const X = (t) => L + ((t - tMin) / span) * (width - L - R);
  const Y = (v) => height - B - (v / top) * (height - T - B);

  const chart = s("svg", {
    class: "chart", viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": `Latency of ${events.length} recent requests`,
  });

  for (let tick = 0; tick <= top + step / 2; tick += step) {
    chart.append(
      s("line", { class: "grid", x1: L, x2: width - R, y1: Y(tick), y2: Y(tick) }),
      s("text", { class: "axis", x: L - 5, y: Y(tick) + 3, "text-anchor": "end" },
        fAxis(tick)));
  }
  for (const { t, label } of timeTicks(tMin, tMax, Math.floor(width / 110))) {
    chart.append(s("text", { class: "axis", x: X(t), y: height - 4, "text-anchor": "middle" }, label));
  }

  if (!events.length) {
    chart.append(s("text", { class: "axis", x: (L + width) / 2, y: height / 2, "text-anchor": "middle" },
      "no events in this window"));
    return chart;
  }

  // Successes first, failures on top. Each mark has a larger hover target.
  const sorted = [...events].sort((a, b) => (a.status === "error") - (b.status === "error"));
  for (const e of sorted) {
    const x = X(e.timestamp_ms), y = Y(e.latency_ms);
    const mark = e.status === "error"
      ? s("path", { class: "err-mark", d: `M${x - 3},${y - 3}L${x + 3},${y + 3}M${x + 3},${y - 3}L${x - 3},${y + 3}` })
      : s("circle", { class: "pt", cx: x, cy: y, r: 2 });
    const tip = `${fTime(e.timestamp_ms)} · ${fMs(e.latency_ms)} ms · ${e.status}` +
      (e.error_type ? ` (${e.error_type})` : "") + `\n${e.request_id}`;
    chart.append(mark, s("circle", { class: "hit", cx: x, cy: y, r: 6 }, s("title", {}, tip)));
  }
  return chart;
}

// --- investigate ------------------------------------------------------------

async function refreshInvestigate() {
  if (!state.version && registry.length) selectVersion(registry[0].version_id);
  const vid = state.version, w = state.window;
  const v = findVersion(vid);

  if (v && vid !== lastInvestigated) {
    // New version: suggest a sibling of the same model for comparison.
    lastInvestigated = vid;
    const sibling = registry.find((x) => x.model_id === v.model_id && x.version_id !== vid);
    if (sibling && !state.compareWith) $("cmp-b").value = sibling.version_id;
    if (state.compareWith === vid) state.compareWith = null;
    if (!state.compareWith) {
      $("compare").replaceChildren(h("p", { class: "empty" }, "Pick a version to compare with."));
    }
  }
  const other = state.compareWith;

  if (!v) {
    $("i-meta").textContent = vid ? `Version ${vid} not found` : "No versions registered";
    return;
  }
  $("i-meta").replaceChildren(
    `${v.model_name} (${v.model_id}) · label ${v.version_label}`,
    v.status === "archived" ? h("span", { class: "tag" }, "archived") : "");

  const filter = state.eventFilter;
  const [m, events, cmp] = await Promise.all([
    metricsOf(vid),
    recentEventsOf(vid),
    other && other !== vid
      ? api(`/compare?version_a=${enc(vid)}&version_b=${enc(other)}&window=${w}`)
      : null,
  ]);
  if (state.view !== "investigate" || vid !== state.version || w !== state.window
    || filter !== state.eventFilter) return;

  withUnit($("i-requests"), fInt(m.request_count));
  $("i-throughput").textContent = `${fRps(m.throughput_rps)} req/s · last ${fWindow(w)}`;
  withUnit($("i-errors"), fInt(m.error_count));
  $("i-errorrate").textContent = m.request_count ? `${fPct(m.error_rate)} error rate` : "no requests";
  const stats = [m.average_latency_ms, m.p50_latency_ms, m.p95_latency_ms, m.p99_latency_ms];
  $("i-latency").querySelectorAll("b").forEach((b, i) => withUnit(b, fMs(stats[i]), "ms"));

  const since = windowStart();
  const recent = events.filter((e) => e.timestamp_ms >= since);
  const now = Date.now();
  $("i-chart").replaceChildren(latencyChart(recent, {
    tMin: recent.length ? Math.min(...recent.map((e) => e.timestamp_ms)) : since,
    tMax: now,
    yMax: recent.length ? Math.max(...recent.map((e) => e.latency_ms)) : 1,
    width: $("i-chart").clientWidth || 560, height: 140,
  }));
  renderEventRows(recent);

  if (cmp) renderCompare(cmp);
}

function renderEventRows(events) {
  const body = $("i-events").tBodies[0];
  if (!events.length) {
    body.replaceChildren(h("tr", {}, h("td", { colspan: 5, class: "empty" },
      `No ${state.eventFilter === "error" ? "errors" : "events"} for this version in the last ${fWindow(state.window)}.`)));
    return;
  }
  body.replaceChildren(...events.map((e) => h("tr", {},
    h("td", { class: "mono" }, fTime(e.timestamp_ms)),
    h("td", { class: "mono" }, e.request_id),
    h("td", { class: "num" }, `${fMs(e.latency_ms)} ms`),
    h("td", { class: `status-${e.status === "error" ? "error" : "success"}` }, e.status),
    h("td", { class: "msg", title: e.error_message || "" }, e.error_type || ""),
  )));
}

function renderCompare(data) {
  const a = data.version_a, b = data.version_b;
  const A = a.metrics, B = b.metrics;
  const rows = [
    ["Requests", fInt(A.request_count), fInt(B.request_count)],
    ["Errors", fInt(A.error_count), fInt(B.error_count)],
    ["Error rate", A.request_count ? fPct(A.error_rate) : "—", B.request_count ? fPct(B.error_rate) : "—"],
    ["Avg latency (ms)", fMs(A.average_latency_ms), fMs(B.average_latency_ms)],
    ["p50 latency (ms)", fMs(A.p50_latency_ms), fMs(B.p50_latency_ms)],
    ["p95 latency (ms)", fMs(A.p95_latency_ms), fMs(B.p95_latency_ms)],
    ["p99 latency (ms)", fMs(A.p99_latency_ms), fMs(B.p99_latency_ms)],
  ];

  // Point out comparisons that the request volumes cannot support.
  const lo = Math.min(A.request_count, B.request_count);
  const hi = Math.max(A.request_count, B.request_count);
  let note = null;
  if (lo === 0) note = "One version has no requests in this window; nothing to compare.";
  else if (lo < 30) note = `Only ${lo} requests on one side; rates and percentiles are unreliable.`;
  else if (hi / lo >= 3) note = `Request volumes differ a lot (${fInt(lo)} vs ${fInt(hi)}); compare rates, not counts.`;

  $("compare").replaceChildren(
    h("table", { class: "data" },
      h("thead", {}, h("tr", {}, h("th", {}, ""),
        h("th", { class: "num" }, a.id), h("th", { class: "num" }, b.id))),
      h("tbody", {}, ...rows.map(([label, x, y]) => h("tr", {},
        h("td", {}, label), h("td", { class: "num" }, x), h("td", { class: "num" }, y))))),
    note ? h("p", { class: "note" }, note) : null);
}

async function runCompare() {
  const other = $("cmp-b").value;
  if (!other) return;
  if (other === state.version) {
    $("compare").replaceChildren(h("p", { class: "empty" }, "Choose a different version."));
    return;
  }
  state.compareWith = other;
  $("compare").replaceChildren(h("p", { class: "empty" }, "Loading…"));
  refresh();
}

// Error search runs on demand only, so refreshes do not replace the results.
async function searchErrors(event) {
  event.preventDefault();
  const kw = $("kw").value.trim();
  const body = $("errors").tBodies[0];
  const show = (text) => body.replaceChildren(h("tr", {}, h("td", { colspan: 4, class: "empty" }, text)));
  if (!kw) return show("Enter a keyword.");

  const params = new URLSearchParams({
    keyword: kw, limit: 50, start_ms: windowStart(), end_ms: Date.now(),
  });
  if ($("kw-scope").checked && state.version) params.set("version_id", state.version);
  lastSearch = Object.fromEntries(params);
  if (devPanel) renderDev();
  show("Searching…");
  try {
    const hits = await api(`/errors?${params}`);
    if (!hits.length) return show(`No error messages matching "${kw}" in the last ${fWindow(state.window)}.`);
    body.replaceChildren(...hits.map((e) => h("tr", {},
      h("td", { class: "mono" }, fTime(e.timestamp_ms)),
      h("td", { class: "mono" }, e.request_id),
      h("td", { class: "mono" }, e.version_id),
      h("td", { class: "msg" }, e.error_message || e.error_type || ""),
    )));
  } catch (e) {
    show(e.status === 422 ? `Invalid search: ${e.message}` : `Search failed: ${e.message}`);
  }
}

// --- developer view: the Redis queries behind each panel -------------------
//
// For the demo. The queries are rebuilt here from the current state (version,
// window, keyword), following app/redis_events.py, app/redis_registry.py and
// app/redis_functions.lua; nothing is captured from the server. If a query
// changes there, update it here too.

const DEV_KEY = "redispulse.dev";
let devPanel = null;        // panel whose queries the drawer shows
let lastSearch = null;      // parameters of the last error search

// redis-cli argument: quoted only when needed (single quotes keep "\" as is).
const cliArg = (a) => (/^[A-Za-z0-9_:.+\-()<>]+$/.test(String(a))
  ? String(a) : `'${String(a).replace(/'/g, "\\'")}'`);

const q = (id, args, per) => {
  const text = args.map(cliArg).join(" ");
  return { id, show: text, copy: text, per };
};

// FCALL window_metrics: per-minute keys collapsed on screen, copied in full.
function fcall(id, v, w, per) {
  const current = Math.floor(Date.now() / 60_000) * 60_000;
  const mins = Array.from({ length: w }, (_, i) => current - i * 60_000);
  const keys = [`version:${v}`, ...mins.map((m) => `metrics:${v}:${m}`),
    ...mins.map((m) => `latency:${v}:${m}`), `latency-merge:${v}`];
  return {
    id, per,
    show: `FCALL window_metrics ${keys.length} version:${v} metrics:${v}:<minute>×${w} ` +
      `latency:${v}:<minute>×${w} latency-merge:${v} ${w} ${w * 60}`,
    copy: ["FCALL", "window_metrics", keys.length, ...keys, w, w * 60].map(cliArg).join(" "),
    inside: [
      { id: `${id}a`, line: `HMGET metrics:${v}:<minute> total errors latency_sum_ms`, per: `× ${w} minutes` },
      { id: `${id}b`, line: `TDIGEST.MERGE latency-merge:${v} <n> latency:${v}:<minute> …` },
      { id: `${id}c`, line: `TDIGEST.QUANTILE latency-merge:${v} 0.5 0.95 0.99` },
    ],
  };
}

// How each metric comes out of one FCALL (id), for a window of w minutes.
const metricValues = (id, w) => [
  ["Requests", `Σ total  [${id}a]`],
  ["Errors", `Σ errors  [${id}a]`],
  ["Error rate", `Σ errors / Σ total  [${id}a]`],
  ["req/s", `Σ total / ${w * 60}  [${id}a]`],
  ["Avg latency", `Σ latency_sum_ms / Σ total  [${id}a]`],
  ["p50 / p95 / p99", `0.5 / 0.95 / 0.99  [${id}c]`],
];

const eventQueries = (v) => [
  q(1, ["TIME"]),
  q(2, ["XREVRANGE", `events:${v}`, "+", `(${Date.now() - 86_400_000}-0`, "COUNT", EVENTS_LIMIT]),
];

const escapeTag = (v) => v.replace(/([^A-Za-z0-9_])/g, "\\$1");

const DEV_PANELS = {
  overview() {
    const w = state.window;
    const m = registry[0]?.model_id || "<model_id>";
    const v = registry[0]?.version_id || "<version_id>";
    return {
      title: "KPI tiles · Performance by version",
      queries: [
        q(1, ["SMEMBERS", "models"]),
        q(2, ["HGETALL", `model:${m}`], "per model"),
        q(3, ["SMEMBERS", `versions:${m}`], "per model"),
        q(4, ["HGETALL", `version:${v}`], "per version"),
        fcall(5, v, w, "per version"),
      ],
      values: [
        { label: "Performance by version (one row per version)", rows: [
          ["Model", "name  [2]"],
          ["Version", "version_id, version_label  [4]"],
          ["Requests", "Σ total  [5a]"],
          ["Error rate", "Σ errors / Σ total  [5a]"],
          ["Avg latency", "Σ latency_sum_ms / Σ total  [5a]"],
          ["p95 latency", "0.95 quantile  [5c]"],
        ] },
        { label: "KPI tiles (all versions)", rows: [
          ["Requests", "Σ Requests of all rows"],
          ["req/s", `Requests / ${w * 60}`],
          ["Errors", "Σ errors of all rows  [5a]"],
          ["Error rate", "Errors / Requests"],
          ["Avg latency", "Σ (Avg latency × Requests) / Requests"],
        ] },
      ],
    };
  },
  activity() {
    return {
      title: "Recent activity",
      queries: eventQueries(state.version || "<version_id>"),
      values: [{ rows: [
        ["Each point", `one entry of [2] with timestamp_ms ≥ now − ${fWindow(state.window)}`],
        ["x", "timestamp_ms  [2]"],
        ["y", "latency_ms  [2]"],
        ["Dot / cross", "status  [2]"],
      ] }],
    };
  },
  "i-kpis"() {
    return {
      title: "KPI tiles",
      queries: [fcall(1, state.version || "<version_id>", state.window)],
      values: [{ rows: metricValues(1, state.window) }],
    };
  },
  "i-events"() {
    const v = state.version || "<version_id>";
    const errors = state.eventFilter === "error";
    const queries = errors
      ? [q(1, ["FT.SEARCH", "idx:events",
        `@version_id:{${escapeTag(v)}} @timestamp_ms:[${windowStart()} ${Date.now()}] @status:{error}`,
        "NOCONTENT", "SORTBY", "timestamp_ms", "DESC", "LIMIT", 0, EVENTS_LIMIT, "DIALECT", 2]),
      q(2, ["HGETALL", "event:<request_id>"], "per key returned by [1]")]
      : eventQueries(v);
    return {
      title: errors ? "Recent events (errors)" : "Recent events",
      queries,
      values: [{ rows: [
        ["Chart points", errors ? "events of [2]"
          : `entries of [2] with timestamp_ms ≥ now − ${fWindow(state.window)}`],
        ["Table rows", "all of those, newest first"],
        ["Time", "timestamp_ms  [2]"],
        ["Request", "request_id  [2]"],
        ["Latency", "latency_ms  [2]"],
        ["Status", "status  [2]"],
        ["Error", "error_type  [2]"],
      ] }],
    };
  },
  compare() {
    const a = state.version || "<version_a>", w = state.window;
    const b = state.compareWith || $("cmp-b").value || "<version_b>";
    return {
      title: "Compare",
      queries: [fcall(1, a, w), fcall(2, b, w)],
      values: [{ label: `${a} from [1], ${b} from [2]`, rows: [
        ["Requests", "Σ total  [1a] [2a]"],
        ["Errors", "Σ errors  [1a] [2a]"],
        ["Error rate", "Σ errors / Σ total  [1a] [2a]"],
        ["Avg latency", "Σ latency_sum_ms / Σ total  [1a] [2a]"],
        ["p50 / p95 / p99", "0.5 / 0.95 / 0.99  [1c] [2c]"],
      ] }],
    };
  },
  errors() {
    const p = lastSearch || {
      keyword: $("kw").value.trim() || "<keyword>", limit: 50,
      start_ms: windowStart(), end_ms: Date.now(),
      version_id: $("kw-scope").checked ? state.version : null,
    };
    // Mirrors error_keyword_terms in app/redis_events.py.
    const terms = p.keyword.replace(/^[.,;:!?'"()[\]]+|[.,;:!?'"()[\]]+$/g, "")
      .split(/[_-]/).map((t) => (t.length >= 2 ? `${t}*` : t)).join(" ");
    const filters = ["@status:{error}", `@error_message:(${terms})`];
    if (p.version_id) filters.push(`@version_id:{${escapeTag(p.version_id)}}`);
    filters.push(`@timestamp_ms:[${p.start_ms} ${p.end_ms}]`);
    return {
      title: "Error search",
      queries: [
        q(1, ["FT.SEARCH", "idx:events", filters.join(" "), "NOCONTENT",
          "SORTBY", "timestamp_ms", "DESC", "LIMIT", 0, p.limit, "DIALECT", 2]),
        q(2, ["HGETALL", "event:<request_id>"], "per key returned by [1]"),
      ],
      values: [{ rows: [
        ["Rows", "keys returned by [1], newest first"],
        ["Time", "timestamp_ms  [2]"],
        ["Request", "request_id  [2]"],
        ["Version", "version_id  [2]"],
        ["Message", "error_message  [2]"],
      ] }],
    };
  },
};

function renderDev() {
  for (const b of document.querySelectorAll(".dev-btn")) {
    b.classList.toggle("active", b.dataset.dev === devPanel);
  }
  const drawer = $("dev-drawer");
  if (!devPanel) { drawer.hidden = true; return; }
  const spec = DEV_PANELS[devPanel]();
  $("dev-title").textContent = spec.title;

  const query = (c) => {
    const copy = h("button", { type: "button", class: "btn copy" }, "Copy");
    copy.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(c.copy); copy.textContent = "Copied"; }
      catch { copy.textContent = "Failed"; }
      setTimeout(() => { copy.textContent = "Copy"; }, 1200);
    });
    return h("li", { class: "dev-q" },
      h("span", { class: "qid" }, `[${c.id}]`),
      h("div", { class: "dev-cmd" },
        h("pre", {}, c.show, c.per ? h("span", { class: "times" }, `   ${c.per}`) : null), copy,
        c.inside ? h("ul", { class: "dev-inside" }, ...c.inside.map((x) => h("li", {},
          h("span", { class: "qid" }, `[${x.id}]`), x.line,
          x.per ? h("span", { class: "times" }, `   ${x.per}`) : null))) : null));
  };

  $("dev-body").replaceChildren(
    h("h3", {}, "Queries"),
    h("ol", { class: "dev-queries" }, ...spec.queries.map(query)),
    h("h3", {}, "Values"),
    ...spec.values.map((g) => h("div", { class: "dev-values" },
      g.label ? h("div", { class: "dev-group" }, g.label) : null,
      h("table", { class: "data" }, h("tbody", {}, ...g.rows.map(([name, formula]) =>
        h("tr", {}, h("td", {}, name), h("td", { class: "mono" }, formula))))))),
  );
  drawer.hidden = false;
}

function setDev(on) {
  document.body.classList.toggle("dev", on);
  localStorage.setItem(DEV_KEY, on ? "1" : "");
  if (!on) { devPanel = null; renderDev(); }
}

// --- wiring -----------------------------------------------------------------

function init() {
  for (const b of $("window").querySelectorAll("button")) {
    b.addEventListener("click", () => {
      location.hash = hashFor(state.view, state.version, Number(b.dataset.window));
    });
  }
  for (const th of $("versions-table").querySelectorAll("th[data-sort]")) {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      state.sort = state.sort.key === key
        ? { key, asc: !state.sort.asc }
        : { key, asc: key === "model_id" || key === "version_id" };
      renderVersionTable([...lastRows]);
    });
  }
  $("i-version").addEventListener("change", (e) => navigate("investigate", e.target.value));
  $("a-version").addEventListener("change", (e) => { selectVersion(e.target.value); loadActivity(); });
  $("cmp-run").addEventListener("click", runCompare);
  for (const b of $("event-filter").querySelectorAll("button")) {
    b.addEventListener("click", () => {
      state.eventFilter = b.dataset.filter;
      for (const o of $("event-filter").querySelectorAll("button")) {
        o.classList.toggle("active", o === b);
        o.setAttribute("aria-pressed", o === b);
      }
      if (devPanel) renderDev();
      refresh();
    });
  }
  $("search-form").addEventListener("submit", searchErrors);
  $("live").addEventListener("change", (e) => setLive(e.target.checked));
  $("dev").checked = localStorage.getItem(DEV_KEY) === "1";
  setDev($("dev").checked);
  $("dev").addEventListener("change", (e) => setDev(e.target.checked));
  for (const b of document.querySelectorAll(".dev-btn")) {
    b.addEventListener("click", () => {
      devPanel = devPanel === b.dataset.dev ? null : b.dataset.dev;
      renderDev();
    });
  }
  $("dev-close").addEventListener("click", () => { devPanel = null; renderDev(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && devPanel) { devPanel = null; renderDev(); }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  window.addEventListener("hashchange", render);
  // Charts are drawn at their real pixel width, so redraw on resize.
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { if (state.view === "overview" && lastEvents) renderActivity(lastEvents); }, 150);
  });

  if (!location.hash) history.replaceState(null, "", hashFor("overview"));
  setLive($("live").checked);
  render();
}

init();
