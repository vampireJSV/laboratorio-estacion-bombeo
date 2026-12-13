#!/usr/bin/env node
// Comprobación automática de la interfaz en un navegador real (Chromium sin cabecera, por CDP).
//
// Carga el panel y la página de auditoría con el sistema en marcha y comprueba que:
//   - no hay excepciones de JavaScript, ni errores en consola, ni peticiones fallidas o con error HTTP;
//   - los datos están REALMENTE pintados (no solo que la página cargue): matriz, sinóptico, gráfica, registro, diagrama, pasos...
// Es la única prueba automática del JavaScript del proyecto.
//
// Requisitos: Node 22+ y un Chromium "headless shell" (CHROME_BIN, o la caché de Playwright). Sin ellos sale con código 77
// («omitido»), para que un ejecutor general no lo cuente como fallo.
//
// Uso:  node scripts/ui_check.mjs [url_base=http://127.0.0.1:8080] [--selftest]
//       --selftest  control negativo: las sondas deben fallar sobre la página equivocada y el detector de errores debe saltar
import { spawn, execSync } from "node:child_process";

const args = process.argv.slice(2);
const selftest = args.includes("--selftest");
const base = (args.find((a) => !a.startsWith("--")) || "http://127.0.0.1:8080").replace(/\/$/, "");
const WAIT_MS = 12000;  // el histórico se pide a la BD, el registro a los 1,8 s y la fila guardada se contrasta a los ~3 s

let bin = process.env.CHROME_BIN;
try {
  bin ||= execSync(`ls -d ${process.env.HOME}/.cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell 2>/dev/null | head -1`).toString().trim();
} catch { /* sin navegador */ }
if (typeof WebSocket === "undefined" || !bin) { console.log("OMITIDO: hace falta Node 22+ y un Chromium headless (CHROME_BIN)"); process.exit(77); }

const sleep = (t) => new Promise((r) => setTimeout(r, t));

async function inspect(url, probe, waitMs = WAIT_MS) {
  const port = 9300 + Math.floor(Math.random() * 500);
  const chrome = spawn(bin, ["--no-sandbox", "--disable-gpu", `--remote-debugging-port=${port}`, "about:blank"], { stdio: "ignore" });
  const problems = [];
  try {
    await sleep(1500);
    const tabs = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
    const ws = new WebSocket(tabs.find((t) => t.type === "page").webSocketDebuggerUrl);
    await new Promise((r) => (ws.onopen = r));
    let id = 0; const pending = new Map(); const requests = new Map();
    ws.onmessage = (m) => {
      const d = JSON.parse(m.data);
      if (d.id && pending.has(d.id)) { pending.get(d.id)(d.result); pending.delete(d.id); return; }
      const p = d.params || {};
      if (d.method === "Runtime.exceptionThrown") problems.push("excepción de JavaScript: " + (p.exceptionDetails.exception?.description || p.exceptionDetails.text));
      if (d.method === "Runtime.consoleAPICalled" && p.type === "error") problems.push("console.error: " + p.args.map((a) => a.value ?? a.description).join(" "));
      if (d.method === "Network.requestWillBeSent") requests.set(p.requestId, p.request.url);
      if (d.method === "Network.responseReceived" && p.response.status >= 400) problems.push(`HTTP ${p.response.status} en ${p.response.url}`);
      if (d.method === "Network.loadingFailed" && !p.canceled) problems.push(`petición fallida (${p.errorText}) ${requests.get(p.requestId) || ""}`);
    };
    const send = (method, params = {}) => new Promise((res) => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
    await send("Runtime.enable"); await send("Network.enable"); await send("Page.enable");
    await send("Emulation.setDeviceMetricsOverride", { width: 1300, height: 1700, deviceScaleFactor: 1, mobile: false });
    await send("Page.navigate", { url });
    await sleep(waitMs);
    const r = await send("Runtime.evaluate", { expression: `(${probe.toString()})()`, returnByValue: true, awaitPromise: true });
    return { checks: r.result.value || [["la sonda no devolvió resultados", false]], problems };
  } finally { chrome.kill(); }
}

// Cada sonda corre DENTRO de la página y devuelve [[descripción, cumple], …]
const panel = () => {
  const $ = (s) => document.querySelector(s), $$ = (s) => [...document.querySelectorAll(s)];
  const vals = $$("#matrix td.cell .val");
  return [
    ["estado de conexión «en directo»", ($("#conn")?.textContent || "").includes("en directo")],
    ["sin aviso de pérdida de conexión", $("#banner")?.classList.contains("hidden") === true],
    ["matriz: 19 celdas (7 + 7 + 5 variables)", vals.length === 19],
    ["matriz: todas con un valor pintado", vals.length > 0 && vals.every((v) => v.textContent.trim() !== "—" && v.textContent.trim() !== "")],
    ["matriz: calidad «good» en la mayoría (punto verde)", $$("#matrix td.cell .dot.q-good").length >= 15],
    ["sinóptico: nivel con cifra", /\d/.test($("#t-level")?.textContent || "")],
    ["sinóptico: el agua tiene altura", Number($("#tank-water")?.getAttribute("height")) > 0],
    ["sinóptico: manómetro con cifra", /\d/.test($("#t-press")?.textContent || "")],
    ["tres chips de dispositivo, todos con comunicación", $$("#dev-chips .chip").length === 3 && $$("#dev-chips .chip.dev-up").length === 3],
    ["histórico: una línea por protocolo", $$("#chart path.series").length === 3],
    ["histórico: leyenda con tres entradas", $$("#legend span").length === 3],
    ["registro: se cargaron filas de la base de datos", $$("#log-source td.t").length > 0 && $$("#log-process td.t").length > 0],
    ["eventos recientes con contenido", $$("#events li").length > 0],
    ["indicador de alarmas presente", ($("#alarm-badge")?.textContent || "").length > 0],
    ["mensajes por segundo recibidos", Number(/\d+/.exec($("#rate")?.textContent || "")?.[0] || 0) > 0],
  ];
};

const audit = () => {
  const $ = (s) => document.querySelector(s), $$ = (s) => [...document.querySelectorAll(s)];
  const flow = $$("#flow text").map((t) => t.textContent).join("\n");
  const received = [...flow.matchAll(/recibidas: ([\d.]+)/g)].map((m) => Number(m[1].replace(/\./g, "")));
  const steps = $$("#steps li");
  return [
    ["estado de conexión «en directo»", ($("#conn")?.textContent || "").includes("en directo")],
    ["diagrama: tres fuentes y el hub con contadores > 0", received.length >= 4 && received.every((n) => n > 0)],
    ["diagrama: base de datos con filas en measurements y raw_log", /measurements: [\d.]+ filas/.test(flow) && /raw_log: [\d.]+ filas/.test(flow)],
    ["diagrama: sin muestras descartadas ni raw descartadas", /descartadas: 0/.test(flow) && /raw descartadas: 0/.test(flow)],
    ["seguir un dato: 5 pasos", steps.length === 5],
    ["seguir un dato: el paso 1 muestra el raw", (steps[0]?.textContent || "").includes("FC04")],
    ["seguir un dato: la fila guardada coincide con la vista en directo", (steps[4]?.textContent || "").includes("✓ idéntico") && (steps[4]?.textContent || "").includes("presente e idéntico")],
    ["feed en crudo con filas", $$("#feed tr").length >= 10],
    ["consultas SQL de ejemplo visibles", ($("#sql")?.textContent || "").includes("raw_log")],
  ];
};

let failures = 0;
function report(title, { checks, problems }) {
  console.log(`\n== ${title}`);
  for (const [desc, ok] of checks) { console.log(`  ${ok ? "OK   " : "FALLO"} ${desc}`); if (!ok) failures++; }
  const uniq = [...new Set(problems)];
  console.log(`  ${uniq.length === 0 ? "OK   " : "FALLO"} sin errores de JavaScript, consola ni red`);
  for (const p of uniq) { console.log(`        ${p}`); failures++; }
}

if (selftest) {
  // Control negativo: las sondas tienen que FALLAR cuando la página no es la que esperan, y el detector de errores tiene que saltar.
  const wrongPanel = await inspect(base + "/audit.html", panel);
  const wrongAudit = await inspect(base + "/", audit);
  const broken = await inspect("data:text/html," + encodeURIComponent(`<script>setTimeout(()=>{throw new Error("fallo provocado")},50);console.error("error provocado")</script>`), () => [], 1500);
  // Una página del mismo origen que pide algo inexistente (desde data: el navegador bloquea las peticiones a 127.0.0.1)
  const notFound = await inspect(base + "/style.css", async () => { await fetch("/no-existe"); await new Promise((r) => setTimeout(r, 400)); return []; }, 1500);
  const fails = (r) => r.checks.filter(([, ok]) => !ok).length;
  const results = [
    [`sonda del panel sobre la página de auditoría: ${fails(wrongPanel)} de ${wrongPanel.checks.length} comprobaciones fallan (esperado: la mayoría)`, fails(wrongPanel) >= wrongPanel.checks.length - 3],
    [`sonda de auditoría sobre el panel: ${fails(wrongAudit)} de ${wrongAudit.checks.length} fallan (esperado: la mayoría)`, fails(wrongAudit) >= wrongAudit.checks.length - 3],
    [`detector de errores: excepción ${broken.problems.some((p) => p.includes("fallo provocado")) ? "detectada" : "NO detectada"}`, broken.problems.some((p) => p.includes("fallo provocado"))],
    [`detector de errores: console.error ${broken.problems.some((p) => p.includes("error provocado")) ? "detectado" : "NO detectado"}`, broken.problems.some((p) => p.includes("error provocado"))],
    [`detector de errores: HTTP 404 ${notFound.problems.some((p) => p.includes("HTTP 404")) ? "detectado" : "NO detectado"}`, notFound.problems.some((p) => p.includes("HTTP 404"))],
  ];
  for (const [d, ok] of results) console.log(`  ${ok ? "OK   " : "FALLO"} ${d}`);
  const allOk = results.every(([, ok]) => ok);
  console.log(allOk ? "autoprueba OK: las comprobaciones detectan páginas incorrectas y errores" : "AUTOPRUEBA FALLIDA");
  process.exit(allOk ? 0 : 1);
}

report("Panel " + base + "/", await inspect(base + "/", panel));
report("Auditoría " + base + "/audit.html", await inspect(base + "/audit.html", audit));
console.log(failures === 0 ? "\nInterfaz: todo OK" : `\nInterfaz: ${failures} fallo(s)`);
process.exit(failures === 0 ? 0 : 1);
