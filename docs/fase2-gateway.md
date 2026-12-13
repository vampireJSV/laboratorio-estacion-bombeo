# Fase 2 — Gateway de adquisición y almacenamiento

El gateway lee los tres simuladores con sus protocolos nativos, normaliza todo a un modelo común y lo guarda en
TimescaleDB. Es un servicio de Python (`gateway/`) que corre en Docker Compose junto al resto.

> Es un laboratorio con simuladores. Lo descrito aquí se ha probado contra ellos, no contra equipos reales.

```
 modbus-plc     --(sondeo cada 1 s)---------+
 opcua-station  --(suscripción, 500 ms)-----+--> Hub (buffer acotado) --> Store --> TimescaleDB
 mqtt-sensors   --(broker MQTT, QoS 1)------+        |                    (lotes, reintento con backoff)
                                                      +--> eventos de comunicación (up / down)
```

## Modelo común

Cada dato es una `Sample`: `dispositivo · variable · valor · calidad · ts · source_ts`.

| Campo | Significado |
|---|---|
| `ts` | Cuándo lo registró el gateway (UTC). Siempre presente. |
| `source_ts` | Cuándo dice la fuente que lo midió. Solo OPC UA y MQTT; Modbus no la tiene. |
| `value` | Número (los booleanos, 0/1). `NULL` si la calidad es `bad` o `no_comm`. |
| `quality` | `good` · `uncertain` · `bad` · `no_comm` (propias, no son las de ningún protocolo). |

### Cómo se rellena cada campo según el protocolo

| | Modbus TCP | OPC UA | MQTT |
|---|---|---|---|
| Cómo llega | Sondeo cada 1 s (`MODBUS_POLL_SECONDS`) | Suscripción de 500 ms; solo **cambios** | El dispositivo publica (QoS 1) |
| `source_ts` | — (no existe) | `SourceTimestamp` del servidor | `ts` del payload, validado |
| `good` | Respuesta correcta | `StatusCode` bueno | Payload válido y en vivo |
| `uncertain` | — | `StatusCode` incierto | Mensaje **retenido**, o `ts` de la fuente en el futuro (> 5 s) |
| `bad` | Excepción Modbus del equipo, o registro no decodificable | `StatusCode` malo, o tipo/valor no numérico | Payload ilegible o sin valor numérico |
| `no_comm` | Fallo de transporte/timeout | Sesión perdida | Broker caído, o `status=offline` / Last Will |

Las reglas están en `gateway/gateway/normalize.py` (puras y con pruebas) y la decodificación Modbus en
`decoders.py`. El mapa de variables (dirección, escala, tipo, orden de palabras, ruta OPC UA, topic) vive en
`config.py` como **datos**: añadir una variable es añadir una línea.

## Qué pasa cuando algo falla

| Caída | Reacción del gateway |
|---|---|
| Un simulador (Modbus / OPC UA) | Evento `down`; una muestra `no_comm` (valor nulo) por cada variable de ese dispositivo; reintento con backoff 1→15 s con jitter; al volver, evento `up` y datos en vivo. Los demás dispositivos no se ven afectados. |
| Sensores MQTT (muertos sin avisar) | El broker publica el Last Will (`status=offline`); el gateway lo trata como caída del dispositivo. |
| Broker MQTT | El gateway detecta la desconexión; paho reconecta solo y el gateway se vuelve a suscribir. |
| Base de datos | Las muestras se acumulan en un buffer en memoria (acotado a 50 000; si se llena descarta lo **más antiguo** y lo cuenta). El gateway reconecta con backoff y vuelca el buffer conservando las marcas de tiempo originales. |
| Excepción inesperada en una fuente | Se registra con su traza, el dispositivo consta como caído y la tarea se reinicia. El proceso no muere. |

Las reconexiones de `pymodbus` y `asyncua` están **desactivadas a propósito**: se gestionan en el gateway para que
cada caída quede registrada, con el mismo backoff y como evento en la base de datos.

## Esquema (`gateway/gateway/schema.sql`, idempotente)

- `measurements(ts, device, variable, value, quality, source_ts)`: *hypertable* de TimescaleDB por `ts`, con índice
  `(device, variable, ts DESC)`.
- `source_events(ts, device, state, detail)`: cambios de comunicación.
- `variables(device, variable, unit, description)`: catálogo (lo consumirá la interfaz).

Consultas útiles (`docker compose exec timescaledb psql -U lab -d lab`):

```sql
-- Último valor de cada variable
select distinct on (device, variable) device, variable, value, quality, ts
from measurements order by device, variable, ts desc;

-- Cuándo y por qué cayó cada dispositivo
select ts, device, state, detail from source_events order by ts;

-- Medias por minuto (solo datos buenos)
select time_bucket('1 minute', ts) m, device, variable, avg(value)
from measurements where quality = 'good' and ts > now() - interval '1 hour'
group by 1, 2, 3 order by 1;
```

## Cómo se ha verificado

`scripts/fase2_resilience.sh` provoca cada caída y comprueba **en la base de datos** (no en los logs) que:
el evento `down` consta, **todas** las variables del dispositivo pasan a `no_comm`, los otros dispositivos siguen
recibiendo datos, el gateway es el **mismo proceso** (misma `StartedAt`, sin reinicios) y `healthy`, y tras
reiniciar vuelve el evento `up` y los datos en vivo. Escenarios: parar Modbus, parar OPC UA, `kill -9` de los
sensores MQTT (Last Will), parar el broker, y parar la base de datos 20 s (se comprueba que hay filas con marca de
tiempo *dentro* del hueco —las amortiguadas— y 0 descartadas).

Pruebas unitarias: `cd gateway && python3 -I -m unittest discover -s tests -t .` (44 pruebas: decodificación,
planificación de lecturas, calidad OPC UA, payloads MQTT, buffer, hub, backoff).

## Límites reconocidos

- **Pérdida si muere el gateway.** El buffer es solo memoria: si el proceso cae con muestras sin volcar, se pierden.
  La garantía de escritura es *al menos una vez* (un lote podría duplicarse si la conexión se corta justo al confirmar).
- **OPC UA solo avisa de cambios.** Una variable que no cambia (`pump_running`, `setpoint`…) no genera muestras, y su
  `source_ts` puede ser de hace horas. Por eso la **pérdida de señal no puede basarse en "sin datos durante N s"** en
  esa fuente: debe usar el estado de la conexión (decisión de la fase 3).
- **Modbus guarda cada sondeo**, haya cambiado o no (sin banda muerta). Simple, pero genera más filas.
- **Sin retención ni compresión** de datos en TimescaleDB.
- **Sin vigilancia por variable.** Hoy la caída es por dispositivo; detectar que *una* variable concreta dejó de llegar
  (p. ej. en MQTT, con el broker vivo) es trabajo de la fase 3.
- **Ruido de `asyncua`** al parar el servidor: la librería imprime una traza interna (`ConnectionError: client is
  disconnected`) desde su propia tarea de publicación. El gateway la gestiona bien (marca la caída y se recupera), pero
  el log es ruidoso. No se ha silenciado para no esconder errores reales de la librería.
- **Reloj.** `ts` usa el reloj del gateway; no hay sincronización de tiempo entre dispositivos ni tratamiento de saltos.
- **Solo lectura.** La escritura de consignas (opcional del plan) no está implementada.
- **Sin seguridad:** mismas limitaciones que los simuladores (OPC UA sin cifrado, MQTT anónimo).
- **Validación de la decodificación Modbus.** Contrastada con la del simulador sobre el mismo instante y coincide dentro de
  la deriva de ~1 s; **no** es una comparación bit a bit (eso queda para las pruebas de integración de la fase 5).
