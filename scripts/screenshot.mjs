#!/usr/bin/env node
// Captura de pantalla de la interfaz con un Chromium sin cabecera, controlado por el protocolo CDP.
// Se usó para generar docs/img/*.png. Es una herramienta de desarrollo opcional: no es necesaria para usar el laboratorio.
//
// Requisitos: Node 22 o superior (WebSocket integrado) y un Chromium "headless shell" (p. ej. el de la caché de
// Playwright). Ruta del navegador en CHROME_BIN; si no se da, se busca en ~/.cache/ms-playwright.
// Por qué no `chromium --screenshot`: esa opción captura antes de que terminen las peticiones fetch y deja huecos.
//
// Uso:  node scripts/screenshot.mjs <url> <salida.png> [milisegundos=9000]
//       EVAL="document.querySelector('#syn-tabs button[data-dev=opcua-station]').click()" node scripts/screenshot.mjs ...
//       (EVAL ejecuta JavaScript en la página a mitad de la espera, p. ej. para elegir una pestaña)
import { spawn, execSync } from "node:child_process";
import { writeFileSync } from "node:fs";

const [url, out, msArg] = process.argv.slice(2);
if (!url || !out) { console.error("uso: node scripts/screenshot.mjs <url> <salida.png> [ms]"); process.exit(2); }
const ms = Number(msArg) || 9000;
const bin = process.env.CHROME_BIN ||
  execSync(`ls -d ${process.env.HOME}/.cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell | head -1`).toString().trim();

const port = 9300 + Math.floor(Math.random() * 500);
const chrome = spawn(bin, ["--no-sandbox", "--disable-gpu", `--remote-debugging-port=${port}`, "--hide-scrollbars", "about:blank"], { stdio: "ignore" });
const sleep = (t) => new Promise((r) => setTimeout(r, t));
try {
  await sleep(1500);
  const tabs = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
  const ws = new WebSocket(tabs.find((t) => t.type === "page").webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let id = 0; const pending = new Map();
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pending.has(d.id)) { pending.get(d.id)(d.result); pending.delete(d.id); } };
  const send = (method, params = {}) => new Promise((res) => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
  await send("Emulation.setDeviceMetricsOverride", { width: 1300, height: 1700, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url });
  await sleep(ms / 2);
  if (process.env.EVAL) await send("Runtime.evaluate", { expression: process.env.EVAL });
  await sleep(ms / 2);
  const shot = await send("Page.captureScreenshot", { format: "png" });
  writeFileSync(out, Buffer.from(shot.data, "base64"));
  console.log("guardada", out);
} finally {
  chrome.kill();
}
