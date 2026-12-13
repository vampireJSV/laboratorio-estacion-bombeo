# Laboratorio de adquisición de datos industriales (con simuladores)

Un laboratorio para aprender y demostrar cómo se adquieren, normalizan, almacenan y visualizan datos de proceso con
**Modbus TCP**, **OPC UA** y **MQTT**, sobre una planta **ficticia**: una estación de bombeo de agua con depósito.
Todo arranca con `docker compose up`.

> **Qué es y qué no es.** Es un laboratorio **con simuladores**. No hay ningún PLC ni dispositivo real, no hay red de campo
> ni ruido eléctrico, y no sustituye la experiencia en planta. Los datos, nombres y valores son inventados para el ejercicio.

![Panel en funcionamiento](docs/img/panel.png)

*El panel con la planta en marcha: sinóptico, la misma variable vista por los tres protocolos y el histórico.*

Desarrollado con ayuda de un agente de IA (Claude Code). Qué se delegó, dónde se equivocó y cómo se verificó cada cosa
está en [`docs/bitacora.md`](docs/bitacora.md).

## Qué hace

```
 simulador Modbus TCP  ── sondeo 1 s ───────┐
 simulador OPC UA      ── suscripción ──────┼─► gateway ──┬─► TimescaleDB ──► histórico y registro
 simulador MQTT + broker ── publicaciones ──┘  (Python)   │   (measurements + raw_log)
                                                          ├─► motor de alarmas ──► alarmas y eventos
                                                          └─► interfaz web en vivo (SSE) ──► navegador
```

1. **Tres simuladores** exponen las mismas variables de proceso, cada uno con su protocolo.
2. **El gateway** las lee, las traduce a un modelo común `(dispositivo, variable, valor, calidad, hora)`, aguanta caídas
   de fuentes y de la base de datos, y las guarda en **TimescaleDB**.
3. **Un motor de alarmas** abre y cierra alarmas (umbrales con histéresis, pérdida de comunicación, dato sin actualizar).
4. **Una interfaz web** muestra el estado en vivo, las alarmas y el histórico, y una **página de auditoría** enseña el
   recorrido de cada dato desde lo que entregó la fuente hasta la fila guardada.

## Arranque rápido

Requisitos: Docker con Compose; `curl` y Python 3 en el host para los scripts de verificación (solo biblioteca estándar, sin `pip`).

```bash
docker compose up -d --build     # primera vez: construye las imágenes (unos minutos)
scripts/smoke.sh                 # comprueba que todo está sano y que los datos fluyen
```

Después abre **<http://127.0.0.1:8080>** (panel) y **<http://127.0.0.1:8080/audit.html>** (auditoría del flujo).
Para ver los datos guardados: `docker compose exec timescaledb psql -U lab -d lab`.

```bash
docker compose logs -f gateway   # qué está haciendo el gateway
docker compose down              # parar (con -v borra también la base de datos)
```

Los valores por defecto sirven tal cual; para cambiar puertos o la velocidad de la simulación, copia `.env.example` a `.env`.
El tiempo simulado va **60× más rápido** que el real (`SIM_TIME_SCALE=60`), así que el nivel del depósito sube y baja en minutos.

### Scripts de verificación

| Script | Qué hace | Duración |
|---|---|---|
| **`scripts/test_all.sh`** | **Ejecutor único**: lanza todo lo de abajo y resume el resultado. `--quick` (por defecto) ≈ 2 min; `--full` ≈ 14 min | 2–14 min |
| `scripts/smoke.sh` | Pruebas unitarias, salud de los 6 servicios, un dato real por protocolo, datos en la base de datos, interfaz web | < 1 min |
| `scripts/fase2_resilience.sh` | Para y reinicia cada fuente, el broker y la base de datos; comprueba en la base de datos que se registra la caída y que todo se recupera | unos minutos |
| `scripts/fase3_alarms.sh` | Inyecta fallos (nivel alto y bajo, simulador caído, sensor colgado, reinicio del gateway, error de protocolo) y comprueba las alarmas | 8 min |
| `scripts/fase4_latency.py` | Mide el retardo «cambio en el simulador → llega a la interfaz» (Modbus y OPC UA) | ~1 min |
| `scripts/ui_check.mjs` | Prueba automática de la interfaz en Chromium sin pantalla (Node 22+). `--selftest` es un control negativo | ~30 s |
| `scripts/measure_resources.py` | Mide CPU y memoria de los contenedores y el ritmo de muestras (método en el propio script) | ~3 min |
| `scripts/audit_wire.py` | Contrasta lo que dice el gateway con el tráfico real de la red (TShark en contenedor). `--selftest` es un control negativo | ~20 s |
| `scripts/screenshot.mjs` | Herramienta opcional: captura de la interfaz con Chromium (Node 22+) | — |

Pruebas unitarias a mano: `(cd simulators && python3 -I -m unittest discover -s tests -t .)` y lo mismo en `gateway/`.

## Qué se ve

| Panel `/` | Auditoría `/audit.html` |
|---|---|
| Sinóptico animado (depósito, bomba, manómetro, termómetro) alimentado por el protocolo que elijas; **matriz de la misma variable por los tres protocolos** con calidad y edad del dato; alarmas activas; eventos; histórico de 2 min a 24 h; registro | Diagrama del recorrido con contadores en vivo; **seguir un dato paso a paso** (raw → regla → valor → calidad → muestra normalizada → fila en la base de datos); feed en crudo; consultas SQL de ejemplo |

![Auditoría del flujo](docs/img/auditoria.png)

Las tres plantas son **independientes** (cada simulador usa su propia semilla): el nivel por Modbus y por OPC UA no coincide, y es lo
esperado. La matriz sirve para comparar *cómo llega* cada dato —OPC UA solo avisa de cambios, Modbus se sondea, MQTT llega cada
2 s—, no para contrastar valores.

### Provocar cosas para verlas

```bash
docker compose stop opcua-station      # a los ~5 s: chip rojo, alarma «Pérdida de comunicación», sinóptico velado
docker compose start opcua-station     # la alarma se cierra sola
docker compose pause mqtt-sensors      # sensor «colgado»: primero «Dato sin actualizar», luego pérdida de comunicación
docker compose unpause mqtt-sensors
# cambiar la consigna de arranque de la bomba al 80 % (Modbus, registro de retención 0, escala ×10):
docker compose exec modbus-plc python -c "from pymodbus.client import ModbusTcpClient as C; c=C('127.0.0.1',port=502); c.connect(); c.write_register(0,800,device_id=1)"
```

| Alarma con un simulador caído | Base de datos parada (el panel en vivo sigue) |
|---|---|
| ![](docs/img/panel-alarma-comunicacion.png) | ![](docs/img/panel-base-de-datos-parada.png) |

## Estado

| Fase | Contenido | Estado |
|---|---|---|
| 0 | `docker compose up` levanta 3 simuladores y la base de datos | **Hecha** |
| 1 | Protocolos a mano + capturas de red anotadas | **Hecha** con TShark ([`docs/fase1-protocolos.md`](docs/fase1-protocolos.md)); sin Wireshark gráfico ni cliente OPC UA externo |
| 2 | Gateway de adquisición y almacenamiento | **Hecha** ([`docs/fase2-gateway.md`](docs/fase2-gateway.md)) |
| 3 | Eventos y alarmas | **Hecha** ([`docs/fase3-alarmas.md`](docs/fase3-alarmas.md)) |
| 4 | Interfaz web en tiempo real (+ auditoría del flujo) | **Hecha** ([`docs/fase4-interfaz.md`](docs/fase4-interfaz.md), [`docs/auditoria-flujo.md`](docs/auditoria-flujo.md)) |
| 5 | Pruebas de integración y de fallo | **Hecha** ([`docs/fase5-pruebas.md`](docs/fase5-pruebas.md)): 157 pruebas unitarias, pruebas de integración, de fallo y de navegador con un ejecutor único (`scripts/test_all.sh`); **sin CI** |
| 6 | Medidas y documentación final | **Hecha** ([`docs/fase6-medidas.md`](docs/fase6-medidas.md)): variables, ritmo, latencia, CPU y memoria con método; README comprobado desde un clon limpio |

## Qué se ha medido y cómo

Todo en una sola máquina, sin carga adicional, el 2026-12-13. Son medidas de este laboratorio, no de un sistema real.

| Medida | Resultado | Método |
|---|---|---|
| Variables | 19 pares dispositivo/variable (Modbus 7, OPC UA 7, MQTT 5) | `config.py`; coincide con `/api/state` |
| Muestras guardadas | ≈ 17–18 por segundo | Registro del gateway (`estado: … (17.5/s)`), media de 30 s en 4 intervalos seguidos |
| Retardo escritura en el simulador → interfaz, **Modbus** | mín 41 · mediana 294 · p95 902 · **máx 988 ms** (15/15 < 1 s) | `scripts/fase4_latency.py`: escritura desde el contenedor, llegada por SSE, relojes del mismo equipo, n = 15 |
| Ídem, **OPC UA** | mín 6 · mediana 150 · p95 443 · máx 480 ms (15/15 < 1 s) | Ídem |
| Tramo gateway → navegador | ≈ 1 ms (máx 4 ms) | Ídem, desglosado |
| Raw del gateway vs cable | Modbus 40/40 y MQTT 26/26 idénticos | `scripts/audit_wire.py`, 10 s de tráfico real; con `--selftest` detecta un valor falseado |
| Resiliencia | 5 fuentes/servicios parados y reiniciados; BD parada 20 s: 0 muestras descartadas del buffer | `scripts/fase2_resilience.sh` |
| Alarmas | `level_high` abre a ≈ 91 % y cierra a ≈ 85 %; `comm_loss` a los 5,0–5,1 s | `scripts/fase3_alarms.sh`, 2 ejecuciones |
| CPU y memoria | Los 6 servicios suman ≈ 47 % de **un** núcleo y ≈ 301 MiB; el gateway, ≈ 4–6 % y ≈ 50 MiB (con 17,5 muestras/s) | `scripts/measure_resources.py`: 20 lecturas de `docker stats` en 99 s; una ejecución por escenario, con 2–5 clientes web abiertos |
| README desde cero | Clon limpio + otros puertos: `up -d --build` en 9 s (caché de Docker presente) y `smoke.sh` todo OK | Hecha por quien escribió el README, en la misma máquina |

Con sondeo Modbus de 1 s el criterio «menos de un segundo» se cumple pero **al borde** y no se puede garantizar: el retardo
máximo teórico es el periodo de sondeo más el tiempo de lectura.

## Servicios

| Servicio | Qué es | Puerto en el host |
|---|---|---|
| `modbus-plc` | «PLC» Modbus TCP (unit id 1); escucha en el 502 dentro del contenedor | `127.0.0.1:5020` |
| `opcua-station` | Servidor OPC UA, `opc.tcp://127.0.0.1:4840/lab/pumping-station` | `127.0.0.1:4840` |
| `mosquitto` + `mqtt-sensors` | Broker MQTT y sensores que publican | `127.0.0.1:1883` |
| `timescaledb` | PostgreSQL 17 + TimescaleDB (usuario y base `lab`) | `127.0.0.1:5433` |
| `gateway` | Lee los tres protocolos, normaliza, guarda, evalúa alarmas y sirve la interfaz (solo lectura) | `127.0.0.1:8080` |

Todos los puertos están ligados a `127.0.0.1`: ningún servicio tiene autenticación.

### Variables

| Variable | Unidad | Notas |
|---|---|---|
| `level` | % | Nivel del depósito |
| `pressure` | bar | Presión de impulsión |
| `temperature` | °C | Temperatura del agua |
| `flow_in` | m³/h | Caudal de entrada |
| `pump_running` | 0/1 | Estado de la bomba |
| `setpoint` | % | Nivel de arranque de la bomba (escribible; se satura entre 40 y 95) |
| `auto_mode` / `pump_command` | 0/1 | Modo automático / orden manual de marcha (escribibles) |

En automático la bomba arranca al llegar al `setpoint` y para al bajar del 30 % (histéresis). En manual sigue `pump_command`.
Una protección contra marcha en seco la para por debajo del 5 %.

### Modbus TCP (`modbus-plc`, unit id 1)

Direcciones en base 0, como viajan en el PDU. Codificación en `simulators/modbus_sim/registers.py`, con pruebas.

| Tabla (función de lectura) | Dir. | Variable | Codificación |
|---|---|---|---|
| Coils (01; escritura 05/15) | 0 | `auto_mode` | 0/1, lectura/escritura |
| | 1 | `pump_command` | 0/1, lectura/escritura |
| Discrete inputs (02) | 0 | `pump_running` | 0/1 |
| Input registers (04) | 0 | `level` | uint16, % × 10 |
| | 1 | `pressure` | uint16, bar × 100 |
| | 2 | `temperature` | int16 en complemento a dos, °C × 10 |
| | 3–4 | `flow_in` | float32 IEEE 754, orden de palabras ABCD (alta primero) |
| Holding registers (03; escritura 06/16) | 0 | `setpoint` | uint16, % × 10, lectura/escritura |

Un unit id distinto de 1 responde con la excepción `0x0B`; una dirección fuera del mapa, con `0x02`.

### OPC UA (`opcua-station`)

Espacio de nombres `urn:lab:pumping-station`. Bajo `Objects/PumpingStation`: `Level`, `Pressure`, `Temperature`, `FlowIn` (Double),
`PumpRunning` (Boolean) y los escribibles `Setpoint` (Double), `AutoMode` y `PumpCommand` (Boolean). Solo modo `NoSecurity`.
Las lecturas traen `StatusCode` y `SourceTimestamp`. El gateway resuelve los nodos por **ruta de navegación**, no por NodeId numérico.

### MQTT (`mqtt-sensors`)

Prefijo `lab/mqtt-sensors/`. Telemetría JSON `{"value", "unit", "ts"}` con QoS 1 cada 2 s: `level`, `pressure`, `temperature`,
`flow_in`. `pump_running` va retenido. `status` es `online`/`offline` retenido; `offline` lo publica el broker mediante Last Will
si el publicador cae sin cerrar la conexión.

## Estructura

```
docker-compose.yml          # 6 servicios con healthchecks; puertos solo en 127.0.0.1
simulators/                 # modbus_sim/, opcua_sim/, mqtt_sim/, common/plant.py (modelo de planta), tests/
gateway/gateway/            # model, decoders, normalize, rawinfo, hub, alarms, store, live, web, sources/{modbus,opcua,mqtt}, static/
gateway/tests/              # pruebas unitarias del gateway
scripts/                    # smoke, fase2_resilience, fase3_alarms, fase4_latency, audit_wire, screenshot
labs/fase1/                 # ejercicios manuales por protocolo + captura y decodificación con TShark
docs/                       # fase1…fase4, auditoria-flujo, bitacora; capturas/ (.pcapng) e img/ (capturas de pantalla)
```

## Decisiones

- **Un dispositivo independiente por protocolo**, cada uno con su propia planta: obliga al gateway a normalizar de verdad y permite
  parar uno sin afectar a los otros. Coste: los valores no coinciden entre protocolos.
- **Un healthcheck por protocolo, no por puerto:** cada simulador trae un `check.py` que lee un dato con un cliente real.
- **Calidad en cuatro niveles propios** (`good`, `uncertain`, `bad`, `no_comm`), derivada según el protocolo; Modbus no trae calidad ni hora y se deriva.
- **Entrega «al menos una vez»** a la base de datos, con buffer acotado en memoria (descarta lo más antiguo y lo cuenta) y reconexión con backoff.
- **Alarmas como lógica pura basada en el tiempo del evento** (histéresis, retardo de activación), con reglas como datos en `config.py`.
- **Interfaz sin dependencias:** servidor HTTP mínimo con la biblioteca estándar, SSE en vez de WebSocket, política CSP estricta, solo lectura.
- **Auditoría en tres capas** (cable / raw de aplicación / normalizado): la evidencia va en una tabla aparte, con retención de 24 h y sin poder bloquear las mediciones.
- **Modbus en el puerto 502 dentro del contenedor** (publicado como 5020): Wireshark clasifica consulta/respuesta por el puerto estándar.
- **API nativa `SimDevice` de pymodbus** (las clases clásicas están obsoletas) y **versiones fijadas**: `pymodbus 3.16.3`, `asyncua 2.2.0`,
  `paho-mqtt 2.2.0`, `psycopg 3.3.10`, `timescale/timescaledb:2.32.3-pg17`, `eclipse-mosquitto:2.1.4-alpine`, `python:3.12-slim`.
- **Código en inglés, documentación en español.**

## Límites reconocidos

**Del laboratorio**
- Son simuladores: sin PLC ni dispositivos reales, sin ruido eléctrico ni latencias de campo. La planta es un modelo simplificado, no hidráulica real.
- Los simuladores no guardan estado: al reiniciarlos, el proceso empieza de cero.
- Sin seguridad: OPC UA en `NoSecurity`, MQTT anónimo y sin TLS, Modbus sin autenticación (como el protocolo). Solo es aceptable porque todo va a `127.0.0.1`.
- La contraseña de la base de datos tiene un valor de desarrollo por defecto, solo para uso local.

**Del gateway**
- El buffer está en memoria: si el proceso del gateway muere durante una caída de la base de datos, esas muestras se pierden.
- OPC UA solo avisa de cambios: «sin dato reciente» es normal y por eso no se aplica la regla `stale` a esa fuente (la cubre la pérdida de comunicación).
- Las alarmas no tienen reconocimiento ni notificaciones.
- `pressure_high` y `temperature_high` solo están probadas con pruebas unitarias sobre la configuración real: **los simuladores no llegan a esos valores** y no se pueden provocar en el sistema completo.

**De la interfaz y la auditoría**
- Solo lectura, sin autenticación y sin validar la cabecera `Host` (posible *DNS rebinding* si se abre una página maliciosa en el mismo navegador; aceptable solo con datos ficticios).
- El JavaScript solo tiene una prueba de navegador (`ui_check.mjs`, Chromium); no hay pruebas unitarias de sus funciones y no se ha probado en otros navegadores ni en móvil.
- El «raw» es el de aplicación (lo que entregan las librerías), no los bytes del cable. **OPC UA no se contrasta contra el cable.**
- La evidencia caduca a las 24 h y no es un registro inmutable: sirve para entender y depurar el flujo, no como prueba con valor legal.
- El retardo máximo con Modbus (988 ms) está al borde del límite de 1 s.

**De la verificación**
- **No hay CI**: `scripts/test_all.sh` es un ejecutor local con código de salida, pero no se ejecuta solo en cada cambio.
- No se ha usado Wireshark gráfico ni un cliente OPC UA externo (p. ej. UaExpert): todo se verificó con las librerías de Python y TShark. Las capturas `.pcapng` están en `docs/capturas/` para abrirlas.
- Las medidas son de una sola máquina y con muestras pequeñas (n = 15 en la latencia; una ejecución de 99 s para CPU y memoria). La latencia Modbus queda al borde de 1 s en dos ejecuciones (máx 988 y 971 ms).

## Documentación

| Documento | Contenido |
|---|---|
| [`docs/fase1-protocolos.md`](docs/fase1-protocolos.md) | Los tres protocolos explicados con tramas y bytes anotados |
| [`docs/fase2-gateway.md`](docs/fase2-gateway.md) | Diseño del gateway, calidad por protocolo, límites |
| [`docs/fase3-alarmas.md`](docs/fase3-alarmas.md) | Motor de alarmas: reglas, ciclo de vida, resultados de la inyección de fallos |
| [`docs/fase4-interfaz.md`](docs/fase4-interfaz.md) | Interfaz: qué se ve, arquitectura, retardo medido, límites |
| [`docs/fase5-pruebas.md`](docs/fase5-pruebas.md) | Ejecutor único, qué cubre cada etapa, cómo se comprobó que las pruebas pueden fallar, límites |
| [`docs/fase6-medidas.md`](docs/fase6-medidas.md) | Medidas con su método: ritmo, latencia, CPU y memoria, prueba desde un clon limpio |
| [`docs/auditoria-flujo.md`](docs/auditoria-flujo.md) | Las tres capas de dato, ejemplos reales, cómo contrastar con el cable |
| [`docs/bitacora.md`](docs/bitacora.md) | Qué se hizo, qué falló y cómo se verificó, fase a fase |
