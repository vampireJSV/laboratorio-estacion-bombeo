# Auditoría del flujo de datos (datos en crudo)

Pregunta que responde: **«¿qué recibió exactamente el gateway, qué decidió hacer con ello y qué quedó guardado?»**

Se ve en **http://127.0.0.1:8080/audit.html** y se comprueba desde la terminal con `scripts/audit_wire.py` y SQL.

![Página de auditoría](img/auditoria.png)

## Las tres capas de "dato"

| Capa | Qué es | Dónde se ve | Se conserva |
|---|---|---|---|
| **A. Cable** | Los bytes que viajan por la red | `scripts/audit_wire.py` (TShark), capturas de la fase 1 | Solo mientras se captura |
| **B. Raw de aplicación** | Lo que la librería entrega al gateway *antes* de interpretarlo: registros Modbus, `DataValue` de OPC UA, topic y payload MQTT, más la regla y la razón de la calidad | Tabla `raw_log`, página de auditoría | **24 h** |
| **C. Normalizado** | `(dispositivo, variable, valor, calidad, ts, source_ts)`: igual para los tres protocolos | Tabla `measurements`, panel, histórico | Sin límite (hoy) |

Cada fila de `measurements` tiene su evidencia en `raw_log` con el mismo `(ts, device, variable)` porque salen de la misma
muestra. «Raw» en este proyecto significa la capa B; la capa A se contrasta aparte.

## El recorrido de un dato

```
 simulador ──protocolo──► fuente (sources/*.py) ──► Sample + raw ──► Hub.emit()
                                                                      │
                          ┌───────────────────────────────────────────┤
                          ▼                    ▼                      ▼
                   AlarmEngine           LiveState (SSE)        SampleBuffer ──► Store ──► measurements
                  (alarms.py)            (navegador)            (≤50.000)        (lotes)    + raw_log
```

| Paso | Qué ocurre | Dónde |
|---|---|---|
| 1. Entrada | Modbus: sondeo cada 1 s de 4 bloques (FC01/02/03/04). OPC UA: notificación de cambio de una suscripción. MQTT: mensaje publicado | `sources/modbus.py`, `opcua.py`, `mqtt.py` |
| 2. Evidencia | Se guarda lo recibido sin tocar: registros, `DataValue`, payload | `rawinfo.py` |
| 3. Decodificación | Escala, signo (complemento a dos), `float32` con orden de palabras, bit → 0/1; `StatusCode` → calidad; JSON → valor | `decoders.py`, `normalize.py` |
| 4. Calidad | Se asigna `good / uncertain / bad / no_comm` y se anota **por qué** (`decision`) | fuentes + `normalize.py` |
| 5. Reparto | El Hub cuenta, avisa al motor de alarmas y a la interfaz, y encola | `hub.py` |
| 6. Almacén | Lotes de ≤ 500 filas cada ~1 s; reintenta si cae la BD | `store.py` |

## Un ejemplo real de cada protocolo

Tomados de la base de datos del laboratorio el 2026-12-13 (no son inventados).

**Modbus: `flow_in` es un `float32` repartido en dos registros.**
`raw_log.raw = {"read":"FC04 inicio=0 cantidad=5","address":3,"raw":[16949,54557],"hex":"4235 D51D","rule":"float32 IEEE-754, orden ABCD (palabra alta primero)"}`
→ `0x4235D51D` como `float32` = **45,4581184387207**, que es el `value` guardado. Se puede reproducir a mano:
`python3 -c "import struct;print(struct.unpack('>f',bytes.fromhex('4235D51D'))[0])"`.

**Modbus: `temperature` es un entero con signo y escala.**
`{"raw":[168],"hex":"00A8","rule":"i16 (complemento a dos) ÷ 10"}` → 168 ÷ 10 = **16,8 °C**. Con `0xFFE2` saldría −3,0 °C.

**OPC UA: el servidor aporta calidad y hora propias.**
`{"path":"PumpingStation/Pressure","value":0.8053…,"type":"float","status":"0x00000000","status_name":"Good","source_ts":"…18:18:40.757104…","server_ts":"…","decision":"StatusCode con gravedad 0 (bueno) → good"}`.
El `source_ts` es la hora que da el servidor; el `ts` de `measurements` es cuando la registró el gateway.

**MQTT: el payload es texto JSON.**
`{"topic":"lab/mqtt-sensors/level","payload":"{\"value\": 57.45, \"unit\": \"%\", \"ts\": \"…\"}","retain":false,"qos":1,"decision":"JSON válido con valor numérico, no retenido → good"}`.

**MQTT retenido → `uncertain`.** Al conectarse, el broker entrega el *último valor conocido* de cada topic (`"retain": true`).
Es un dato real pero no es telemetría viva, así que se marca `uncertain` (`decision`: «mensaje retenido…»). Es la razón de que
la página de auditoría muestre «uncertain 1» en la fuente MQTT tras cada reinicio del gateway.

**Sin valor (`no_comm`).** Cuando cae una fuente se genera una muestra por variable sin valor y con el motivo:
`{"event":"source_down","detail":"broker desconectado: Normal disconnection","decision":"dispositivo sin comunicación → no_comm, sin valor…"}`.

## Cómo auditar

1. **Página `/audit.html`**: diagrama con contadores en vivo (recibidas por fuente y calidad, buffer, descartadas, escritas, filas
   en `raw_log`); *seguir un dato* (raw → regla → valor → calidad → muestra normalizada → comparación con la fila guardada);
   feed en crudo con filtro y pausa.
2. **SQL** (las consultas de la propia página, probadas):
   ```bash
   docker compose exec timescaledb psql -U lab -d lab
   ```
   ```sql
   -- lo normalizado junto a lo que entregó la fuente
   SELECT m.ts, m.variable, m.value, m.quality, r.raw
   FROM measurements m JOIN raw_log r USING (ts, device, variable)
   WHERE m.device = 'modbus-plc' ORDER BY m.ts DESC LIMIT 10;
   -- ¿por qué hay muestras sin valor?
   SELECT m.ts, m.device, m.variable, m.quality, r.raw->>'decision' FROM measurements m
   JOIN raw_log r USING (ts, device, variable) WHERE m.value IS NULL ORDER BY m.ts DESC LIMIT 20;
   ```
3. **Contraste con el cable:** `python3 scripts/audit_wire.py 10` captura 10 s con TShark y compara, una a una, las respuestas
   Modbus y las publicaciones MQTT con `raw_log`. `--selftest` falsea un valor y comprueba que la comparación lo detecta.
4. **El registro del propio gateway:** `docker compose logs -f gateway` (caídas, reconexiones, alarmas, errores).

## Qué se comprobó (2026-12-13)

- `scripts/audit_wire.py` con tráfico real: **Modbus 40/40 comparaciones idénticas** (10 respuestas × 4 variables; los registros
  del cable son los mismos que guardó el gateway) y **MQTT 26/26 payloads idénticos**. Retardo entre que el paquete pasa
  por la red y el gateway registra la muestra: mediana ≈ 0,4 ms, máx ≈ 0,5 ms (mismo equipo, relojes comunes).
- Control negativo: con `--selftest`, un valor falseado se detecta (1 diferencia de 24 comparaciones).
- Cobertura: 0 mediciones sin evidencia en `raw_log` desde que existe la tabla (consulta de la propia página).
- La fila guardada coincide con la muestra vista en directo en valor, calidad y `raw` (paso 5 de «seguir un dato»).
- 122 pruebas unitarias; entre ellas, que un `NaN` o un carácter NUL en un payload no pueden romper el guardado.
- Con el JSON de evidencia hay una fila extra por muestra: tras 4,7 min había 4.558 filas en `raw_log` y 2 MB
  (con índices). Extrapolado linealmente serían del orden de 0,6 GB al día: por eso la retención es de 24 h.

## Decisiones

- **La evidencia no puede bloquear los datos.** Se escribe en una transacción aparte y *no se reintenta*: un valor que
  Postgres rechazara (jsonb inválido) fallaría siempre y, reencolado, impediría guardar las mediciones. Se cuenta
  (`raw descartadas`) y se avisa en el registro. Antes se sanea todo (`json_safe`): sin NaN, sin NUL, con tamaño acotado.
- **Retención de 24 h** con la política de TimescaleDB (chunks de 1 h) en lugar de borrados manuales.
- **Una tabla aparte y no una columna en `measurements`:** así la retención de lo crudo es distinta de la de lo normalizado.
- **`raw` no entra en la igualdad ni en el hash de `Sample`:** no cambia la lógica ni las pruebas existentes.

## Límites reconocidos

- **«Raw» de aplicación no es «raw de cable».** El gateway no ve los bytes: ve lo que la librería (`pymodbus`, `asyncua`,
  `paho`) ya extrajo. Para los bytes está TShark; el contraste se hace con `audit_wire.py`.
- **OPC UA no se contrasta contra el cable** (cuerpo binario sin disector aquí). Solo se comprobó a mano en la fase 1.
- **No es un registro de auditoría inmutable.** Cualquiera con acceso a la base de datos puede modificarlo, y la evidencia
  caduca a las 24 h. Sirve para entender y depurar el flujo (trazabilidad técnica), no como prueba con valor legal.
- **Mejor esfuerzo:** si la conexión con la BD cae justo después de guardar un lote, esas mediciones se quedan sin su
  evidencia (se acepta; no se pierde el dato).
- El contraste de `audit_wire.py` empareja por hora (tolerancia de 50 ms antes y 1 s después); con muchas lecturas por
  segundo habría que emparejar por identificador de transacción Modbus.
- La captura solo ve el tráfico mientras corre; no es un histórico del cable.
