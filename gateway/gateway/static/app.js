"use strict";
/* Interfaz del laboratorio. Sin dependencias ni recursos externos.
   Los datos entran por SSE (/api/stream); el histórico y el registro se piden a /api/history y /api/log.
   Todo el texto que viene del servidor se inserta con textContent (nunca innerHTML). */

const $ = (sel, root = document) => root.querySelector(sel);
const SVGNS = "http://www.w3.org/2000/svg";

const S = {
  meta: null,
  samples: new Map(),   // "dispositivo|variable" -> muestra
  devices: {},          // dispositivo -> "up" | "down"
  active: new Map(),    // "dispositivo|variable|regla" -> info de la alarma
  selected: null,       // dispositivo que alimenta el sinóptico
  dirty: false,
  msgs: 0,
  cells: new Map(),     // refs a celdas de la matriz
};

const VAR_ORDER = ["level", "pressure", "temperature", "flow_in", "pump_running", "auto_mode", "setpoint"];
const VAR_ES = { level: "Nivel", pressure: "Presión", temperature: "Temperatura", flow_in: "Caudal de entrada",
  pump_running: "Bomba", auto_mode: "Modo", setpoint: "Consigna de arranque" };
const RULE_ES = { level_high: "Nivel alto", level_low: "Nivel bajo", pressure_high: "Presión alta",
  temperature_high: "Temperatura alta", comm_loss: "Pérdida de comunicación", stale: "Dato sin actualizar" };
const QUALITY_ES = { good: "bueno", uncertain: "incierto", bad: "erróneo", no_comm: "sin comunicación" };
const DECIMALS = { level: 1, pressure: 2, temperature: 1, flow_in: 1, setpoint: 1 };

const nf = {};
const num = (x, d) => (nf[d] ||= new Intl.NumberFormat("es-ES", { minimumFractionDigits: d, maximumFractionDigits: d })).format(x);

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function svg(tag, attrs) {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  return e;
}

function fmt(variable, x) {
  if (x === null || x === undefined) return "—";
  if (variable === "pump_running") return x >= 0.5 ? "En marcha" : "Parada";
  if (variable === "auto_mode") return x >= 0.5 ? "Automático" : "Manual";
  return num(x, DECIMALS[variable] ?? 1);
}
const unitOf = (v) => S.meta.variables[v]?.unit ?? "";
const label = (devId) => S.meta.devices.find((d) => d.id === devId)?.label ?? devId;
const hhmmss = (iso) => new Date(iso).toLocaleTimeString("es-ES");

function ageText(iso) {
  const ms = Math.max(0, Date.now() - Date.parse(iso));
  if (ms < 10000) return "hace " + num(ms / 1000, 1) + " s";
  if (ms < 120000) return "hace " + Math.round(ms / 1000) + " s";
  return "hace " + Math.round(ms / 60000) + " min";
}

/* valor numérico utilizable de una variable (null si no hay dato válido) */
function value(dev, variable) {
  const s = S.samples.get(dev + "|" + variable);
  return s && s.value !== null && (s.quality === "good" || s.quality === "uncertain") ? s.value : null;
}

/* ---------- construcción de la interfaz a partir de /api/meta ---------- */
function build() {
  const tabs = $("#syn-tabs");
  for (const d of S.meta.devices) {
    const b = el("button", "", d.label);
    b.type = "button"; b.setAttribute("role", "tab"); b.dataset.dev = d.id;
    b.addEventListener("click", () => { S.selected = d.id; markDirty(); });
    tabs.append(b);
  }
  S.selected = S.meta.devices[0].id;

  const chips = $("#dev-chips");
  for (const d of S.meta.devices) {
    const c = el("span", "chip dev-down"); c.dataset.dev = d.id;
    c.append(el("i", "dot"), el("span", "", d.label));
    chips.append(c);
  }

  // matriz variable x dispositivo
  const head = el("tr"); head.append(el("th", "", "Variable"));
  for (const d of S.meta.devices) head.append(el("th", "", d.label));
  $("#matrix thead").append(head);
  for (const v of VAR_ORDER) {
    const tr = el("tr");
    const td = el("td", "var", VAR_ES[v]); td.append(el("small", "", S.meta.variables[v]?.description ?? ""));
    tr.append(td);
    for (const d of S.meta.devices) {
      if (!d.variables.includes(v)) { tr.append(el("td", "na", "no publica esta variable")); continue; }
      const cell = el("td", "cell");
      const dot = el("i", "dot q-no_comm"), val = el("span", "val", "—"), unit = el("span", "unit", ""), age = el("small", "age", "");
      cell.append(dot, val, unit, age); tr.append(cell);
      S.cells.set(d.id + "|" + v, { cell, dot, val, unit, age });
    }
    $("#matrix tbody").append(tr);
  }

  // selector de la gráfica
  for (const v of VAR_ORDER) {
    if (v === "pump_running" || v === "auto_mode") continue;  // 0/1: se ven mejor como eventos
    const o = el("option", "", `${VAR_ES[v]}${unitOf(v) ? " (" + unitOf(v) + ")" : ""}`); o.value = v;
    $("#hist-var").append(o);
  }
  $("#hist-var").addEventListener("change", loadHistory);
  $("#hist-min").addEventListener("change", loadHistory);

  // umbrales que dependen de config.py: zona roja del manómetro y marca del termómetro.
  // (las líneas de alarma del depósito, 90 % y 15 %, están fijas en el SVG y coinciden con config.py)
  const press = S.meta.thresholds.find((t) => t.rule === "pressure_high");
  if (press) $("#gauge-red").setAttribute("d", arc(press.limit / 8, 1));
  const tmp = S.meta.thresholds.find((t) => t.rule === "temperature_high");
  if (tmp) { const y = 190 - (tmp.limit / 50) * 120; $("#thermo-limit").setAttribute("y1", y); $("#thermo-limit").setAttribute("y2", y); }
}

/* arco del manómetro entre las fracciones f0 y f1 de la escala (0..1), centro (520,226), radio 55 */
function arc(f0, f1) {
  const pt = (f) => [520 - 55 * Math.cos(Math.PI * f), 226 - 55 * Math.sin(Math.PI * f)];
  const [x0, y0] = pt(f0), [x1, y1] = pt(f1);
  return `M ${x0.toFixed(1)} ${y0.toFixed(1)} A 55 55 0 0 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`;
}

/* ---------- pintado ---------- */
function markDirty() {
  if (S.dirty) return;
  S.dirty = true;
  requestAnimationFrame(() => { S.dirty = false; render(); });
}

function render() {
  if (!S.meta) return;
  renderChips(); renderSynoptic(); renderMatrix(); renderAlarms();
}

function renderChips() {
  for (const c of $("#dev-chips").children) {
    const up = S.devices[c.dataset.dev] === "up";
    c.className = "chip " + (up ? "dev-up" : "dev-down");
    c.title = up ? "comunicación establecida" : "sin comunicación";
  }
  const n = S.active.size;
  const crit = [...S.active.values()].some((a) => a.severity === "critical" || a.rule === "comm_loss" || a.rule === "level_high" || a.rule === "pressure_high");
  const b = $("#alarm-badge");
  b.className = "chip " + (n === 0 ? "badge-ok" : crit ? "badge-crit" : "badge-warn");
  b.textContent = n === 0 ? "Sin alarmas" : n === 1 ? "1 alarma activa" : n + " alarmas activas";
}

function renderSynoptic() {
  const d = S.selected;
  for (const b of $("#syn-tabs").children) b.setAttribute("aria-selected", String(b.dataset.dev === d));
  const down = S.devices[d] !== "up";
  $("#syn-down").classList.toggle("hidden", !down);
  $("#syn-down-sub").textContent = down ? `${label(d)}: se muestran los últimos valores como no fiables` : "";

  const lvl = value(d, "level"), prs = value(d, "pressure"), tmp = value(d, "temperature"), flw = value(d, "flow_in");
  const run = value(d, "pump_running"), auto = value(d, "auto_mode"), sp = value(d, "setpoint");
  const alarmOn = (rule) => [...S.active.values()].some((a) => a.device === d && a.rule === rule);

  // depósito
  const h = lvl === null ? 0 : Math.max(0, Math.min(100, lvl)) * 2.5;
  $("#tank-water").setAttribute("y", 300 - h); $("#tank-water").setAttribute("height", h);
  $("#tank").classList.toggle("alarm", alarmOn("level_high") || alarmOn("level_low"));
  setText("#t-level", lvl === null ? "— %" : num(lvl, 1) + " %", lvl === null || alarmOn("level_high") || alarmOn("level_low"), alarmOn("level_high") || alarmOn("level_low"));
  const spy = 300 - (sp ?? 70) * 2.5;
  for (const id of ["#sp-line"]) { $(id).setAttribute("y1", spy); $(id).setAttribute("y2", spy); }
  $("#sp-label").setAttribute("y", spy - 4);
  $("#sp-label").textContent = sp === null ? "arranque —" : `arranque ${num(sp, 0)} %`;
  $("#sp-line").classList.toggle("hidden", sp === null);

  // entrada y bomba
  setText("#t-flow", flw === null ? "Entrada — m³/h" : `Entrada ${num(flw, 1)} m³/h`, flw === null);
  $("#flow-in-anim").classList.toggle("on", flw !== null && flw > 0.5);
  $("#pump").classList.toggle("run", run !== null && run >= 0.5);
  $("#flow-out-anim").classList.toggle("on", run !== null && run >= 0.5);
  $("#t-pump").textContent = run === null ? "estado desconocido" : run >= 0.5 ? "EN MARCHA" : "parada";

  // manómetro
  const pv = prs === null ? 0 : Math.max(0, Math.min(8, prs));
  $("#needle").style.transform = `rotate(${(pv / 8) * 180}deg)`;
  setText("#t-press", prs === null ? "— bar" : num(prs, 2) + " bar", prs === null, alarmOn("pressure_high"));

  // temperatura (escala 0–50 °C)
  const th = tmp === null ? 0 : Math.max(0, Math.min(50, tmp)) / 50 * 120;
  $("#thermo-fill").setAttribute("y", 190 - th); $("#thermo-fill").setAttribute("height", th);
  $("#thermo-fill").classList.toggle("alarm", alarmOn("temperature_high"));
  setText("#t-temp", tmp === null ? "— °C" : num(tmp, 1) + " °C", tmp === null, alarmOn("temperature_high"));

  $("#t-mode").textContent = "Modo: " + (auto === null ? "—" : auto >= 0.5 ? "automático" : "manual");
  $("#t-sp").textContent = sp === null ? "Arranque en —" : `Arranque en ${num(sp, 0)} %`;
}
function setText(sel, text, dim, alarm) {
  const e = $(sel); e.textContent = text;
  e.classList.toggle("dim", !!dim); e.classList.toggle("alarm", !!alarm);
}

function renderMatrix() {
  for (const [key, c] of S.cells) {
    const [dev, variable] = key.split("|");
    const s = S.samples.get(key);
    if (!s) { c.val.textContent = "—"; c.unit.textContent = ""; c.age.textContent = "sin datos"; c.dot.className = "dot q-no_comm"; continue; }
    c.dot.className = "dot q-" + s.quality;
    c.dot.title = "calidad: " + (QUALITY_ES[s.quality] ?? s.quality);
    c.val.textContent = fmt(variable, s.value);
    c.unit.textContent = s.value !== null && unitOf(variable) ? " " + unitOf(variable) : "";
    c.cell.classList.toggle("stale", s.value === null);
    c.age.dataset.ts = s.ts;
    c.age.textContent = s.value === null ? QUALITY_ES[s.quality] : ageText(s.ts);
  }
}
/* la "edad" avanza sola, sin necesidad de datos nuevos */
function tickAges() {
  for (const c of S.cells.values()) {
    if (c.age.dataset.ts && !c.cell.classList.contains("stale")) c.age.textContent = ageText(c.age.dataset.ts);
  }
  const r = $("#rate"); r.textContent = S.connected ? `${S.msgs} msg/s` : ""; S.msgs = 0;
}

function renderAlarms() {
  const ul = $("#active");
  ul.replaceChildren();
  const items = [...S.active.values()].sort((a, b) => (b.severity === "critical") - (a.severity === "critical"));
  for (const a of items) {
    const li = el("li", a.severity === "critical" || a.rule === "comm_loss" ? "critical" : "");
    const what = RULE_ES[a.rule] ?? a.rule;
    li.append(el("div", "what", `${what} · ${label(a.device)}${a.variable && a.variable !== "*" ? " · " + (VAR_ES[a.variable] ?? a.variable) : ""}`));
    const bits = [];
    if (a.ts || a.opened_ts) bits.push("desde " + hhmmss(a.ts || a.opened_ts));
    const v = a.value ?? a.opened_value;
    if (v !== null && v !== undefined && a.variable !== "*") bits.push("valor al abrir: " + fmt(a.variable, v) + (unitOf(a.variable) ? " " + unitOf(a.variable) : ""));
    if (a.detail) bits.push(a.detail);
    li.append(el("div", "meta", bits.join(" · ")));
    ul.append(li);
  }
  $("#active-empty").classList.toggle("hidden", items.length > 0);
}

/* ---------- datos en vivo (SSE) ---------- */
let stream, logTimer;
function connect() {
  stream = new EventSource("/api/stream");
  stream.onopen = () => setConn(true);
  stream.onerror = () => setConn(false);
  stream.addEventListener("snapshot", (e) => {
    const j = JSON.parse(e.data);
    S.samples.clear();
    for (const s of j.samples) S.samples.set(s.device + "|" + s.variable, s);
    S.devices = j.devices;
    const keep = new Map();
    for (const a of j.active_alarms) {
      const k = `${a.device}|${a.variable}|${a.rule}`;
      keep.set(k, { ...(S.active.get(k) || {}), ...a });
    }
    S.active = keep;
    markDirty(); loadLog();
  });
  stream.addEventListener("sample", (e) => {
    const s = JSON.parse(e.data); S.msgs++;
    S.samples.set(s.device + "|" + s.variable, s); markDirty();
  });
  stream.addEventListener("device", (e) => {
    const d = JSON.parse(e.data); S.devices[d.device] = d.state; markDirty(); soonLog();
  });
  stream.addEventListener("alarm", (e) => {
    const a = JSON.parse(e.data), k = `${a.device}|${a.variable}|${a.rule}`;
    if (a.kind === "raise") S.active.set(k, a); else S.active.delete(k);
    markDirty(); soonLog();
  });
  stream.addEventListener("process", () => soonLog());
}
function setConn(on) {
  S.connected = on;
  const c = $("#conn"); c.className = "chip " + (on ? "conn-on" : "conn-off");
  c.lastChild.textContent = on ? "en directo" : "reconectando…";
  $("#banner").classList.toggle("hidden", on);
}

/* ---------- registro (BD) ---------- */
function soonLog() { clearTimeout(logTimer); logTimer = setTimeout(loadLog, 1800); }  // el almacén escribe cada ~1 s

async function loadLog() {
  try {
    const r = await fetch("/api/log"); const j = await r.json();
    if (!r.ok) throw new Error(j.error || r.status);
    $("#log-msg").textContent = "";
    for (const row of j.alarms) {  // completa los datos de las alarmas que seguían activas al conectar
      const k = `${row.device}|${row.variable}|${row.rule}`;
      if (row.state === "active" && S.active.has(k)) S.active.set(k, { ...row, ...S.active.get(k), opened_ts: row.opened_ts });
    }
    fillTable("#log-alarms", j.alarms.map((a) => [hhmmss(a.opened_ts), (RULE_ES[a.rule] ?? a.rule) + " · " + label(a.device) +
      (a.variable !== "*" ? " · " + (VAR_ES[a.variable] ?? a.variable) : ""), a.state === "active" ? ["active", "activa"] : ["cleared", "cerrada " + hhmmss(a.cleared_ts)]]));
    fillTable("#log-process", j.process.map((e) => [hhmmss(e.ts), `${VAR_ES[e.variable] ?? e.variable} (${label(e.device)}): ${fmt(e.variable, e.old)} → ${fmt(e.variable, e.new)}`]));
    fillTable("#log-source", j.source.map((e) => [hhmmss(e.ts), `${label(e.device)}: ${e.state === "up" ? "comunicación establecida" : "SIN comunicación"}`]));
    // lista corta de eventos recientes junto al sinóptico
    const ev = [...j.process.map((e) => ({ ts: e.ts, text: `${VAR_ES[e.variable] ?? e.variable} (${label(e.device)}): ${fmt(e.variable, e.old)} → ${fmt(e.variable, e.new)}` })),
      ...j.source.map((e) => ({ ts: e.ts, text: `${label(e.device)}: ${e.state === "up" ? "comunicación establecida" : "sin comunicación"}` })),
      ...j.alarms.map((a) => ({ ts: a.opened_ts, text: `Alarma ${RULE_ES[a.rule] ?? a.rule} (${label(a.device)})` }))]
      .sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts)).slice(0, 8);
    const ul = $("#events"); ul.replaceChildren();
    for (const e of ev) { const li = el("li"); li.append(el("time", "", hhmmss(e.ts)), document.createTextNode(e.text)); ul.append(li); }
    markDirty();
  } catch (err) {
    $("#log-msg").textContent = "registro no disponible (la base de datos no responde)";
  }
}
function fillTable(sel, rows) {
  const tb = $(sel + " tbody"); tb.replaceChildren();
  if (rows.length === 0) { const tr = el("tr"); tr.append(el("td", "", "sin registros")); tb.append(tr); return; }
  for (const r of rows) {
    const tr = el("tr"); tr.append(el("td", "t", r[0]));
    const td = el("td", "", r[1]);
    if (r[2]) { td.append(document.createTextNode(" ")); td.append(el("span", "pill " + r[2][0], r[2][1])); }
    tr.append(td); tb.append(tr);
  }
}

/* ---------- histórico ---------- */
let histToken = 0;
async function loadHistory() {
  const token = ++histToken, v = $("#hist-var").value, m = $("#hist-min").value;
  try {
    const r = await fetch(`/api/history?variable=${encodeURIComponent(v)}&minutes=${encodeURIComponent(m)}`);
    const j = await r.json();
    if (token !== histToken) return;  // llegó tarde: ya se pidió otra cosa
    if (!r.ok) throw new Error(j.error || r.status);
    $("#chart-msg").textContent = Object.keys(j.series).length ? "" : "Aún no hay datos en este intervalo.";
    drawChart(j);
  } catch (err) {
    if (token === histToken) { $("#chart").replaceChildren(); $("#chart-msg").textContent = "Histórico no disponible: " + err.message; }
  }
}

function drawChart(j) {
  const W = 900, H = 280, L = 52, R = 12, T = 10, B = 26;
  const root = $("#chart"); root.replaceChildren();
  const tMax = Date.now(), tMin = tMax - j.minutes * 60000;
  const thr = S.meta.thresholds.filter((t) => t.variable === j.variable);
  let lo = Infinity, hi = -Infinity;
  for (const pts of Object.values(j.series)) for (const [, y] of pts) { lo = Math.min(lo, y); hi = Math.max(hi, y); }
  for (const t of thr) { lo = Math.min(lo, t.limit); hi = Math.max(hi, t.limit); }
  if (!isFinite(lo)) { lo = 0; hi = 1; }
  if (hi - lo < 1e-6) { lo -= 1; hi += 1; }
  const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
  const X = (t) => L + ((t - tMin) / (tMax - tMin)) * (W - L - R), Y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);

  for (let i = 0; i <= 4; i++) {
    const v = lo + ((hi - lo) * i) / 4, y = Y(v);
    root.append(svg("line", { class: "grid", x1: L, x2: W - R, y1: y, y2: y }));
    const t = svg("text", { class: "axis", x: L - 6, y: y + 4, "text-anchor": "end" }); t.textContent = num(v, hi - lo < 10 ? 2 : 0); root.append(t);
  }
  for (let i = 0; i <= 4; i++) {
    const t = tMin + ((tMax - tMin) * i) / 4, x = X(t);
    root.append(svg("line", { class: "grid", x1: x, x2: x, y1: T, y2: H - B }));
    const tx = svg("text", { class: "axis", x, y: H - 8, "text-anchor": i === 0 ? "start" : i === 4 ? "end" : "middle" });
    tx.textContent = new Date(t).toLocaleTimeString("es-ES", j.minutes > 30 ? { hour: "2-digit", minute: "2-digit" } : undefined); root.append(tx);
  }
  for (const t of thr) {
    const y = Y(t.limit);
    root.append(svg("line", { class: "thr", x1: L, x2: W - R, y1: y, y2: y }));
    const tx = svg("text", { class: "thr-t", x: W - R - 2, y: y - 4, "text-anchor": "end" }); tx.textContent = `${RULE_ES[t.rule] ?? t.rule}: ${t.limit}`; root.append(tx);
  }
  const maxGap = Math.max(j.bucket_s * 3000, 15000);  // un hueco mayor es falta de datos: no se une con una línea
  const legend = $("#legend"); legend.replaceChildren();
  const dashes = { "modbus-plc": "", "opcua-station": "7 4", "mqtt-sensors": "2 3" };
  for (const d of S.meta.devices) {
    const pts = j.series[d.id]; if (!pts || !pts.length) continue;
    let path = "", prev = null;
    for (const [t, y] of pts) {
      path += (prev === null || t - prev > maxGap ? "M" : "L") + X(t).toFixed(1) + " " + Y(y).toFixed(1) + " ";
      prev = t;
    }
    const p = svg("path", { class: "series", d: path }); p.style.stroke = `var(--c-${d.id})`;
    if (dashes[d.id]) p.setAttribute("stroke-dasharray", dashes[d.id]);
    root.append(p);
    const item = el("span"); const i = el("i"); i.style.borderTopColor = `var(--c-${d.id})`;
    if (dashes[d.id]) i.style.borderTopStyle = d.id === "opcua-station" ? "dashed" : "dotted";
    item.append(i, document.createTextNode(d.label)); legend.append(item);
  }
}

/* ---------- arranque ---------- */
async function start() {
  S.meta = await (await fetch("/api/meta")).json();
  build(); connect(); markDirty();
  loadHistory(); setInterval(loadHistory, 5000);
  setInterval(loadLog, 15000);
  setInterval(tickAges, 1000);
  setInterval(markDirty, 1000);
}
start().catch((e) => { $("#banner").classList.remove("hidden"); $("#banner").textContent = "No se pudo cargar la interfaz: " + e.message; });
