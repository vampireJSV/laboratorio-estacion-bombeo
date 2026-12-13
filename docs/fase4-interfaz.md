# Fase 4 — Interfaz web en tiempo real

Se abre en **http://127.0.0.1:8080** (con `docker compose up -d --build`). Es una interfaz de **solo lectura**:
muestra lo que el gateway ya sabe; no escribe nada en los dispositivos.

![Panel](img/panel.png)

## Qué se ve

| Zona | Qué muestra | De dónde sale |
|---|---|---|
| Cabecera | Conexión con el gateway, estado de cada dispositivo (verde/rojo), nº de alarmas activas, mensajes/s | Memoria del gateway (SSE) |
| **Sinóptico** | Depósito (nivel, líneas de alarma y de arranque), entrada, bomba (gira si está en marcha), manómetro con zona roja, termómetro, modo. El depósito, el nivel, la presión y la temperatura se pintan en rojo si su alarma está activa. Pestañas para elegir **qué protocolo** alimenta el dibujo | Memoria (SSE) |
| Alarmas activas / eventos recientes | Alarmas abiertas ahora y últimos cambios (bomba, comunicación, alarmas) | Memoria + base de datos |
| **Misma variable, tres protocolos** | Una fila por variable y una columna por protocolo: valor, calidad (punto de color) y edad del dato | Memoria (SSE) |
| **Histórico** | Gráfica de cualquier variable, de 2 min a 24 h, con una línea por protocolo y los umbrales de alarma | TimescaleDB (`time_bucket`) |
| Registro | Últimas alarmas, cambios de estado del proceso y de comunicación | TimescaleDB |

Cosas que conviene mirar para entender el sistema:

- **Las tres plantas son independientes.** Cada simulador tiene su propia semilla: el nivel por Modbus y por OPC UA no
  coincide, y es lo esperado. La matriz sirve para comparar *cómo llega* cada dato, no para contrastar valores.
- **La edad del dato.** Modbus se sondea cada 1 s y MQTT publica cada 2 s, así que su edad oscila entre 0 y 1–2 s.
  OPC UA solo avisa de **cambios**: el modo o la consigna pueden marcar "hace 90 s" y es normal (hallazgo de la fase 2).
- **Calidad.** Verde = bueno, ámbar = incierto (p. ej. MQTT retenido), rojo = erróneo, gris = sin comunicación.
- **Un dispositivo caído** vela el sinóptico con "SIN COMUNICACIÓN", pone "—" en la matriz y deja un hueco (no une
  con una recta) en el histórico.

## Cómo provocar cosas para verlas

```bash
docker compose stop opcua-station     # a los ~5 s: chip rojo, alarma "Pérdida de comunicación", sinóptico velado
docker compose start opcua-station    # se cierra sola
docker compose pause mqtt-sensors     # sensor "colgado": primero "Dato sin actualizar", luego pérdida de comunicación
docker compose unpause mqtt-sensors
scripts/fase3_alarms.sh               # el escenario completo (4-5 min), incluido el nivel alto
```

El nivel alto (>90 %) con la planta en automático no ocurre solo. `scripts/fase3_alarms.sh` lo fuerza por Modbus
(modo manual + bomba parada) y lo deja todo como estaba.

## Arquitectura

```
fuentes ──► Hub.emit() ──► SampleBuffer ──► Store ──► TimescaleDB
                │                                         ▲
                ├─► AlarmEngine                           │ (consultas de solo lectura)
                └─► LiveState ──► cola por cliente ──► WebServer ──► navegador
                       (último valor de cada variable)      /api/stream (SSE)
                                                            /api/state /api/meta /api/history /api/log
```

- **`gateway/live.py`**: guarda el último valor de cada variable y reparte cada novedad ya serializada a los clientes
  conectados. Cada cliente tiene una cola acotada (500): si no consume, se le expulsa y el navegador reconecta solo
  con una foto nueva. Un cliente lento **no puede frenar la adquisición**.
- **`gateway/web.py`**: servidor HTTP mínimo con la biblioteca estándar (sin dependencias nuevas). Solo GET.
- **`gateway/static/`**: `index.html`, `style.css`, `app.js`. Sin librerías ni recursos externos (funciona sin internet).
- El `Hub` llama a la interfaz como al motor de alarmas: **si falla, se registra y la adquisición sigue**.

### Decisiones

- **SSE y no WebSocket:** el flujo es solo servidor → navegador; SSE reconecta solo y no necesita librería.
- **Estado en vivo desde memoria, histórico desde la base de datos:** con la base de datos parada (comprobado con la
  interfaz abierta) el sinóptico, la matriz y las alarmas activas siguen en vivo; `/api/history` y `/api/log` responden 503
  en ~15 ms y la página lo indica ("Histórico no disponible", "registro no disponible"). Al volver la base de datos se
  recupera sola. Mientras tanto "Eventos recientes" queda vacío, porque sale del registro.
- **Servidor propio en lugar de aiohttp/FastAPI:** son ~280 líneas con seis rutas de lectura, se prueba sin Docker y evita una
  dependencia. A cambio no hay HTTP/1.1 persistente, ni compresión, ni HTTP/2. Para más que esto, mejor un framework.
- **Sin scripts ni estilos en línea:** la política `Content-Security-Policy: default-src 'self'` bloquea cualquier
  inyección, y todo texto que viene del servidor se inserta con `textContent`.
- **Variables y umbrales desde `/api/meta`**, generado a partir de `config.py`: la interfaz no repite los límites de
  las alarmas (salvo las líneas del 90 % y el 15 % del depósito, fijas en el dibujo SVG; ver límites).
- **Laravel/Reverb:** no se usa. La interfaz es una página estática más una API de lectura; si el proyecto creciera
  (usuarios, permisos, escritura de consignas con auditoría), sería razonable ponerle delante una aplicación web.

## Retardo "cambio en el simulador → interfaz"

Criterio de la fase: *menos de un segundo*. Medido con `scripts/fase4_latency.py` (15 escrituras de consigna por protocolo,
2026-12-13, una sola máquina, sin carga adicional):

| Protocolo | mín | mediana | p95 | máx | < 1 s |
|---|---|---|---|---|---|
| Modbus TCP (sondeo 1 s) | 41 ms | 294 ms | 902 ms | **988 ms** | 15/15 |
| OPC UA (suscripción 500 ms) | 6 ms | 150 ms | 443 ms | 480 ms | 15/15 |

- **Método:** se escribe `setpoint` desde dentro del contenedor del simulador con su cliente de protocolo, anotando la hora
  justo antes; se escucha `/api/stream` como lo haría el navegador y se resta la hora de llegada del valor nuevo. Los
  relojes son los del mismo equipo. Se desglosa en escritura→gateway y gateway→cliente: **el segundo tramo es ~1 ms
  (máx. 4 ms)**; casi todo el retardo es el intervalo de muestreo de la fuente.
- **Lectura honesta:** el criterio se cumple en las 30 medidas, pero con Modbus el máximo (988 ms) está al borde: el retardo
  máximo teórico es el periodo de sondeo (1 s) más el tiempo de lectura. Con sondeo de 1 s **no se puede garantizar** < 1 s;
  habría que sondear más rápido (`MODBUS_POLL_SECONDS`), a costa de más tráfico.
- **No incluye** el pintado del navegador (un fotograma, ~16 ms) ni la escritura en la base de datos. MQTT no se midió porque
  el simulador publica por su cuenta cada 2 s y no se le puede provocar un cambio.
- n = 15 por protocolo: sirve para ver el orden de magnitud y el tope, no para estadísticas finas.

## Cómo se validó

- 101 pruebas unitarias del gateway al cerrar la interfaz (20 nuevas; después se añadió la auditoría, ver [`auditoria-flujo.md`](auditoria-flujo.md): 122): reparto SSE, expulsión de clientes lentos, el fallo de la interfaz no
  detiene la adquisición, validación de parámetros contra inyección, solo-GET, sin recorrido de rutas, cabeceras CSP,
  la página no contiene scripts/estilos en línea ni recursos externos, el apagado no espera a los clientes abiertos).
- `scripts/smoke.sh` ampliado (paso 7): página, estado, flujo SSE, histórico desde la base de datos y rechazo de POST.
- Comprobación visual con un navegador real (Chromium headless controlado por CDP) en dos situaciones: funcionamiento normal
  y con el simulador OPC UA parado (alarma, sinóptico velado, huecos en la gráfica).

## Límites reconocidos

- **El JavaScript no tiene pruebas automáticas.** Se comprobó a mano con capturas en dos escenarios; un cambio futuro podría
  romperlo sin que ningún test lo detecte. La parte de servidor sí tiene pruebas.
- **Sin autenticación ni validación de la cabecera `Host`.** Solo se publica en `127.0.0.1`, pero una página maliciosa
  abierta en el mismo navegador podría intentar leer la API mediante *DNS rebinding*. Aceptable con datos ficticios; no lo
  sería con datos reales.
- Las líneas de alarma del depósito (90 % y 15 %) están en el SVG y deben coincidir con `config.py` a mano.
- El histórico agrega con la media por tramos (hasta 300 puntos por serie): un pico más corto que el tramo se suaviza.
- El registro de alarmas se lee de la base de datos cada 15 s y 1,8 s después de cada novedad; la lista de alarmas activas
  sí es inmediata.
- Al parar el gateway de forma ordenada, el dispositivo MQTT queda registrado como caído (la conexión con el broker se cierra);
  es comportamiento de la fase 2, visible ahora en "Eventos recientes" tras cada reinicio.
- Solo se ha probado en Chromium; el diseño responsive no se ha revisado en un móvil.
