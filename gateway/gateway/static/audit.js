"use strict";
/* Auditoría del flujo: diagrama con contadores, seguimiento de un dato y feed en crudo.
   Todo texto que viene del servidor se inserta con textContent. */

const $ = (sel, root = document) => root.querySelector(sel);
const SVGNS = "http://www.w3.org/2000/svg";
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
const sv = (tag, attrs, text) => { const e = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v); if (text !== undefined) e.textContent = text; return e; };
const nf = new Intl.NumberFormat("es-ES");
const nf1 = new Intl.NumberFormat("es-ES", { maximumFractionDigits: 1, minimumFractionDigits: 1 });

const S = { meta: null, samples: new Map(), recent: new Map(), devices: {}, feed: [], paused: false, stats: null, prevStats: null, trace: null, connected: false, msgs: 0 };
const VAR_ES = { level: "Nivel", pressure: "Presión", temperature: "Temperatura", flow_in: "Caudal de entrada",
  pump_running: "Bomba", auto_mode: "Modo", setpoint: "Consigna de arranque" };
const FEED_MAX = 80;

/* ---------- diagrama ---------- */
const FLOW = {};  // id -> elemento de texto dinámico
function box(g, id, x, y, w, h, cls, title, subtitle, lines) {
  const r = sv("rect", { class: "box " + cls, x, y, width: w, height: h, rx: 8 }); g.append(r);
  g.append(sv("text", { class: "t", x: x + 10, y: y + 20 }, title));
  if (subtitle) g.append(sv("text", { class: "s", x: x + 10, y: y + 35 }, subtitle));
  lines.forEach((l, i) => { const t = sv("text", { class: "n", x: x + 10, y: y + 54 + i * 15 }); g.append(t); FLOW[id + i] = t; });
  FLOW[id] = r;
}
function arrow(g, id, d, label, lx, ly) {
  const p = sv("path", { class: "arrow", d }); g.append(p); FLOW[id] = p;
  if (label) g.append(sv("text", { class: "al", x: lx, y: ly }, label));
}
function buildFlow() {
  const svg = $("#flow");
  const defs = sv("defs", {}), marker = sv("marker", { id: "ah", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" });
  marker.append(sv("path", { d: "M0 0 L10 5 L0 10 z", fill: "var(--pipe)" }));
  defs.append(marker); svg.append(defs);
  const g = sv("g", {}); svg.append(g);
  const sims = [["modbus-plc", "Simulador Modbus TCP", "«PLC» ficticio · unit 1", "sondeo 1 s · FC01-04"],
                ["opcua-station", "Simulador OPC UA", "servidor · ns propio", "suscripción · 500 ms"],
                ["mqtt-sensors", "Simulador MQTT", "sensores → Mosquitto", "publish 2 s · QoS 1"]];
  const srcName = { "modbus-plc": "Fuente Modbus", "opcua-station": "Fuente OPC UA", "mqtt-sensors": "Fuente MQTT" };
  sims.forEach(([dev, title, sub, label], i) => {
    const y = 20 + i * 130, cy = y + 45;
    g.append(sv("rect", { class: "box sim", x: 10, y: y + 10, width: 160, height: 70, rx: 8 }));
    g.append(sv("text", { class: "t", x: 20, y: y + 36 }, title));
    g.append(sv("text", { class: "s", x: 20, y: y + 52 }, sub));
    arrow(g, "a-in-" + dev, `M170 ${cy} L300 ${cy}`, label, 176, cy - 7);
    box(g, "src-" + dev, 300, y, 170, 90, "", srcName[dev], "traduce al modelo común", ["", "", ""]);
    arrow(g, "a-hub-" + dev, `M470 ${cy} C 505 ${cy}, 505 ${160 + i * 60}, 540 ${160 + i * 60}`);
  });
  box(g, "hub", 540, 120, 140, 190, "hub", "Hub", "reparte cada muestra", ["", "", "", ""]);
  const outs = [["alarm", 10, 80, "", "Motor de alarmas", "reglas y umbrales", 2], ["live", 105, 80, "", "Interfaz en vivo", "SSE al navegador", 2],
                ["store", 200, 80, "", "Almacén", "lotes de ≤ 1 s", 2]];
  for (const [id, y, h, cls, title, sub, n] of outs) {
    box(g, id, 740, y, 190, h, cls, title, sub, Array(n).fill(""));
    arrow(g, "a-" + id, `M680 215 C 710 215, 710 ${y + h / 2}, 740 ${y + h / 2}`);
  }
  box(g, "db", 740, 320, 190, 90, "db", "TimescaleDB", "measurements + raw_log (24 h)", ["", "", ""]);
  arrow(g, "a-db", "M835 280 L835 320");
}
function setT(id, text, bad) { const t = FLOW[id]; if (t) { t.textContent = text; t.classList.toggle("bad", !!bad); } }

function renderFlow() {
  const st = S.stats, prev = S.prevStats;
  if (!st) return;
  const dt = prev ? (Date.parse(st.now) - Date.parse(prev.now)) / 1000 : 0;
  let total = 0, totalRate = 0;
  for (const [dev, d] of Object.entries(st.devices)) {
    const rate = prev && dt > 0 ? (d.received - prev.devices[dev].received) / dt : 0;
    total += d.received; totalRate += rate;
    const q = d.by_quality, down = d.state !== "up";
    setT("src-" + dev + "0", `recibidas: ${nf.format(d.received)} (${nf1.format(rate)}/s)`);
    setT("src-" + dev + "1", `good ${q.good || 0} · uncertain ${q.uncertain || 0}`);
    setT("src-" + dev + "2", `bad ${q.bad || 0} · no_comm ${q.no_comm || 0}`, (q.bad || 0) + (q.no_comm || 0) > 0 && down);
    FLOW["src-" + dev].classList.toggle("down", down);
    FLOW["a-in-" + dev].classList.toggle("live", !down);
    FLOW["a-hub-" + dev].classList.toggle("live", !down);
  }
  setT("hub0", `recibidas: ${nf.format(total)}`);
  setT("hub1", `${nf1.format(totalRate)} muestras/s`);
  setT("hub2", `en buffer: ${st.buffer.queued}`);
  setT("hub3", `descartadas: ${st.buffer.dropped}`, st.buffer.dropped > 0);
  setT("alarm0", `alarmas activas: ${st.alarms_active}`, st.alarms_active > 0);
  setT("alarm1", "");
  setT("live0", `clientes conectados: ${st.web_clients}`);
  setT("live1", `expulsados por lentos: ${st.web_evictions}`, st.web_evictions > 0);
  for (const id of ["a-alarm", "a-live", "a-store"]) FLOW[id].classList.add("live");
  if (st.store) {
    const s = st.store, ps = prev && prev.store ? (s.written - prev.store.written) / dt : 0;
    setT("store0", `escritas: ${nf.format(s.written)} (${nf1.format(Math.max(0, ps))}/s)`);
    setT("store1", s.connected ? "base de datos: conectada" : "base de datos: CAÍDA (se acumula)", !s.connected);
    setT("db0", `measurements: ${nf.format(s.written)} filas`);
    setT("db1", `raw_log: ${nf.format(s.raw_written)} filas`);
    setT("db2", `raw descartadas: ${s.raw_dropped}`, s.raw_dropped > 0);
    FLOW.db.classList.toggle("down", !s.connected);
    FLOW["a-db"].classList.toggle("live", s.connected);
  }
}
async function pollStats() {
  try {
    const r = await fetch("/api/stats"); if (!r.ok) return;
    S.prevStats = S.stats; S.stats = await r.json(); renderFlow();
  } catch { /* se reintenta en el siguiente ciclo */ }
}

/* ---------- formato de lo crudo ---------- */
function rawText(raw) {
  if (!raw) return "—";
  if (raw.p === "modbus") return raw.exception !== undefined ? `${raw.read} · excepción ${raw.exception}` : `${raw.read} · @${raw.address} = ${raw.hex}`;
  if (raw.p === "opcua") return `${raw.path} = ${raw.value} (${raw.type}) · ${raw.status} ${raw.status_name ?? ""}`.trim();
  if (raw.p === "mqtt") return `${raw.topic}  ${raw.payload}${raw.retain ? "  [retenido]" : ""}  QoS${raw.qos}`;
  if (raw.event) return `${raw.event}: ${raw.detail}`;
  return JSON.stringify(raw);
}
const canon = (o) => JSON.stringify(o, (_, v) => (v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).sort()) : v));
const fmtVal = (v) => (v === null || v === undefined ? "— (sin valor)" : String(Math.round(v * 1e6) / 1e6));

/* ---------- seguir un dato ---------- */
function stepsFor(sample, rows) {
  const out = [];
  const raw = sample ? sample.raw : null;
  const dev = $("#t-dev").value, variable = $("#t-var").value;
  if (!sample) return [{ title: "Sin datos todavía", cls: "warn", text: `El gateway aún no ha recibido ${dev}/${variable}.` }];

  // 1 raw
  const kv = raw ? Object.entries(raw).filter(([k]) => k !== "decision" && k !== "rule").map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join("\n") : "(la muestra no trae evidencia)";
  out.push({ title: "Lo que entregó la fuente (raw)", note: raw && raw.p === "modbus" ? "Respuesta Modbus ya extraída por la librería: lista de registros de 16 bits (o bits)." :
    raw && raw.p === "opcua" ? "Notificación de cambio de la suscripción: el Variant, su StatusCode y las marcas de tiempo." :
    raw && raw.p === "mqtt" ? "Mensaje publicado: topic y payload tal cual (texto) más las banderas del paquete MQTT." :
    "Evento del propio gateway: no hay dato de la fuente.", pre: kv });

  // 2 interpretación
  let how = "";
  if (raw && raw.p === "modbus" && raw.rule) {
    how = `Regla configurada: ${raw.rule}`;
    const m = /÷ ([\d.]+)/.exec(raw.rule);
    if (m && raw.raw.length === 1) { let w = raw.raw[0]; if (raw.rule.startsWith("i16") && w >= 0x8000) w -= 0x10000; how += `\nCuenta: ${w} ÷ ${m[1]} = ${fmtVal(sample.value)}`; }
    else if (raw.raw && raw.raw.length === 2) how += `\nPalabras: 0x${raw.hex.replace(" ", " 0x")} → float32 = ${fmtVal(sample.value)}`;
  } else if (raw && raw.p === "opcua") how = "El Variant se convierte a número; el StatusCode se traduce a calidad por sus 2 bits altos (00 bueno, 01 incierto, 1x malo).";
  else if (raw && raw.p === "mqtt") how = "El payload es JSON {value, ts}: se extrae value (número) y ts (hora de la fuente, con zona horaria).";
  else how = raw && raw.decision ? raw.decision : "—";
  out.push({ title: "Cómo se interpreta", pre: how });

  // 3 valor y calidad
  const cls = sample.quality === "good" ? "ok" : sample.quality === "uncertain" ? "warn" : "bad";
  out.push({ title: "Valor y calidad asignados", cls, pre: `valor: ${fmtVal(sample.value)} ${S.meta.variables[variable]?.unit ?? ""}\ncalidad: ${sample.quality}${raw && raw.decision ? "\nmotivo: " + raw.decision : ""}` });

  // 4 normalizada
  const { raw: _r, ...norm } = sample;
  out.push({ title: "Muestra normalizada (modelo común)", note: "Igual para los tres protocolos: dispositivo, variable, valor, calidad, hora del gateway y (si la hay) hora de la fuente.", pre: JSON.stringify(norm, null, 1).replace(/\n\s*/g, " ") });

  // 5 base de datos: la última fila guardada se contrasta con la muestra que ESTA página vio en directo con el mismo ts
  if (rows === null) out.push({ title: "En la base de datos", cls: "warn", pre: "No se pudo consultar (la base de datos no responde)." });
  else if (rows === undefined || rows.length === 0) out.push({ title: "En la base de datos", cls: "warn", pre: "Consultando…" });
  else {
    const row = rows[0];
    const seen = (S.recent.get(dev + "|" + variable) || []).find((s) => Date.parse(s.ts) === Date.parse(row.ts));
    const lines = [`última fila guardada: ts=${row.ts}  valor=${fmtVal(row.value)}  calidad=${row.quality}`];
    let cls = "warn";
    if (!seen) lines.push("No hay en memoria una muestra con ese ts (es anterior a la apertura de esta página): no se puede contrastar.");
    else {
      const sameVal = row.value === seen.value || (row.value !== null && seen.value !== null && Math.abs(row.value - seen.value) < 1e-9);
      const sameQ = row.quality === seen.quality, rawOk = !!(row.raw && seen.raw && canon(row.raw) === canon(seen.raw));
      lines.push(`contraste con la muestra vista en directo (mismo ts):`);
      lines.push(`  valor     ${sameVal ? "✓ idéntico" : "✗ distinto"}`, `  calidad   ${sameQ ? "✓ idéntica" : "✗ distinta"}`,
        `  raw_log   ${row.raw ? (rawOk ? "✓ presente e idéntico" : "✗ presente pero distinto") : "✗ ausente (descartada o más de 24 h)"}`);
      cls = sameVal && sameQ && rawOk ? "ok" : "bad";
    }
    out.push({ title: "En la base de datos (measurements + raw_log)", cls, pre: lines.join("\n") });
  }
  return out;
}
function renderSteps() {
  const dev = $("#t-dev").value, variable = $("#t-var").value;
  const steps = stepsFor(S.samples.get(dev + "|" + variable), S.trace && S.trace.key === dev + "|" + variable ? S.trace.rows : undefined);
  const ol = $("#steps"); ol.replaceChildren();
  for (const s of steps) {
    const li = el("li", s.cls || ""); li.append(el("h3", "", s.title));
    if (s.note) li.append(el("p", "", s.note));
    if (s.text) li.append(el("p", "", s.text));
    if (s.pre !== undefined) li.append(el("pre", "", s.pre));
    ol.append(li);
  }
}
async function pollTrace() {
  const dev = $("#t-dev").value, variable = $("#t-var").value; if (!dev || !variable) return;
  let rows = null;
  try {
    const r = await fetch(`/api/trace?device=${encodeURIComponent(dev)}&variable=${encodeURIComponent(variable)}&n=20`);
    if (r.ok) rows = (await r.json()).rows;
  } catch { rows = null; }
  S.trace = { key: dev + "|" + variable, rows }; renderSteps();
}

/* ---------- feed ---------- */
function feedPassesFilter(s) { const d = $("#f-dev").value, v = $("#f-var").value; return (!d || s.device === d) && (!v || s.variable === v); }
function renderFeed() {
  const tb = $("#feed"); tb.replaceChildren();
  for (const s of S.feed.filter(feedPassesFilter).slice(0, FEED_MAX)) {
    const tr = el("tr");
    tr.append(el("td", "", new Date(s.ts).toLocaleTimeString("es-ES", { hour12: false }) + "." + String(new Date(s.ts).getMilliseconds()).padStart(3, "0")),
      el("td", "", s.device), el("td", "", s.variable), el("td", "raw", rawText(s.raw)), el("td", "", fmtVal(s.value)), el("td", "", s.quality));
    tb.append(tr);
  }
}

/* ---------- SSE ---------- */
function connect() {
  const es = new EventSource("/api/stream");
  es.onopen = () => setConn(true); es.onerror = () => setConn(false);
  es.addEventListener("snapshot", (e) => {
    const j = JSON.parse(e.data); S.samples.clear(); S.devices = j.devices;
    for (const s of j.samples) { S.samples.set(s.device + "|" + s.variable, s); remember(s); }
    renderSteps();
  });
  es.addEventListener("sample", (e) => {
    const s = JSON.parse(e.data); S.msgs++; S.samples.set(s.device + "|" + s.variable, s); remember(s);
    if (!S.paused) { S.feed.unshift(s); if (S.feed.length > 400) S.feed.length = 400; dirtyFeed = true; }
    dirtySteps = true;
  });
  es.addEventListener("device", (e) => { const d = JSON.parse(e.data); S.devices[d.device] = d.state; });
}
let dirtyFeed = false, dirtySteps = false;
function remember(s) {  // últimas muestras vistas de cada variable: para contrastarlas con lo que quedó en la base de datos
  const k = s.device + "|" + s.variable, a = S.recent.get(k) || [];
  a.unshift(s); if (a.length > 40) a.length = 40; S.recent.set(k, a);
}
function setConn(on) { S.connected = on; $("#conn").className = "chip " + (on ? "conn-on" : "conn-off"); $("#conn").lastChild.textContent = on ? "en directo" : "reconectando…"; $("#banner").classList.toggle("hidden", on); }

/* ---------- arranque ---------- */
const SQL = `-- Lo normalizado junto a lo que entregó la fuente (Modbus, últimas 10)
SELECT m.ts, m.variable, m.value, m.quality, r.raw
FROM measurements m JOIN raw_log r USING (ts, device, variable)
WHERE m.device = 'modbus-plc' ORDER BY m.ts DESC LIMIT 10;

-- Modbus: registros crudos, regla y resultado
SELECT m.ts, r.raw->>'hex' AS registros, r.raw->>'rule' AS regla, m.value
FROM measurements m JOIN raw_log r USING (ts, device, variable)
WHERE m.device = 'modbus-plc' AND m.variable = 'temperature' ORDER BY m.ts DESC LIMIT 10;

-- ¿Por qué hay muestras sin valor?
SELECT m.ts, m.device, m.variable, m.quality, r.raw->>'decision' AS motivo
FROM measurements m JOIN raw_log r USING (ts, device, variable)
WHERE m.value IS NULL ORDER BY m.ts DESC LIMIT 20;

-- Calidad por dispositivo en la última hora
SELECT device, quality, count(*) FROM measurements WHERE ts > now() - interval '1 hour' GROUP BY 1, 2 ORDER BY 1, 2;

-- Mediciones sin evidencia desde que existe raw_log (debería ser 0 salvo raw descartadas)
SELECT count(*) FROM measurements m LEFT JOIN raw_log r USING (ts, device, variable)
WHERE r.ts IS NULL AND m.ts > (SELECT min(ts) FROM raw_log) AND m.ts < now() - interval '5 seconds';

-- Ejecutar:  docker compose exec timescaledb psql -U lab -d lab`;

async function start() {
  S.meta = await (await fetch("/api/meta")).json();
  $("#sql").textContent = SQL;
  for (const d of S.meta.devices) { for (const sel of ["#t-dev", "#f-dev"]) { const o = el("option", "", d.label); o.value = d.id; $(sel).append(o); } }
  const fillVars = (sel, dev, withAll) => {
    const s = $(sel), prev = s.value; s.replaceChildren(); if (withAll) { const o = el("option", "", "todas"); o.value = ""; s.append(o); }
    const vars = dev ? S.meta.devices.find((d) => d.id === dev).variables : [...new Set(S.meta.devices.flatMap((d) => d.variables))];
    for (const v of vars) { const o = el("option", "", VAR_ES[v] ?? v); o.value = v; s.append(o); }
    if ([...s.options].some((o) => o.value === prev)) s.value = prev;
  };
  fillVars("#t-var", $("#t-dev").value, false); fillVars("#f-var", "", true);
  $("#t-dev").addEventListener("change", () => { fillVars("#t-var", $("#t-dev").value, false); S.trace = null; renderSteps(); pollTrace(); });
  $("#t-var").addEventListener("change", () => { S.trace = null; renderSteps(); pollTrace(); });
  $("#f-dev").addEventListener("change", renderFeed); $("#f-var").addEventListener("change", renderFeed);
  $("#f-pause").addEventListener("click", () => { S.paused = !S.paused; $("#f-pause").textContent = S.paused ? "Reanudar" : "Pausar"; });
  buildFlow(); connect(); pollStats(); pollTrace();
  setInterval(pollStats, 1000); setInterval(pollTrace, 2000);
  setInterval(() => { if (dirtyFeed) { dirtyFeed = false; renderFeed(); } if (dirtySteps) { dirtySteps = false; renderSteps(); } }, 400);
  setInterval(() => { $("#rate").textContent = S.connected ? `${S.msgs} msg/s` : ""; S.msgs = 0; }, 1000);
}
start().catch((e) => { $("#banner").classList.remove("hidden"); $("#banner").textContent = "No se pudo cargar la página: " + e.message; });
