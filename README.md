# Laboratorio de adquisición de datos industriales (con simuladores)

Laboratorio para aprender y demostrar la adquisición de datos con **Modbus TCP**, **OPC UA** y **MQTT**,
sobre una planta **ficticia**: una estación de bombeo de agua con depósito.

> **Qué es y qué no es.** Es un laboratorio con simuladores. No hay ningún PLC ni dispositivo real,
> y no sustituye experiencia en planta. Los datos, nombres y valores son inventados para el ejercicio.

## Estado

| Fase | Contenido | Estado |
|---|---|---|
| 0 | `docker compose up` levanta 3 simuladores y la base de datos | **Hecha** (ver [Verificación](#verificación)) |
| 1 | Protocolos a mano + capturas anotadas | **Hecha** con TShark; ver [`docs/fase1-protocolos.md`](docs/fase1-protocolos.md). Sin Wireshark gráfico ni cliente OPC UA externo |
| 2 | Gateway de adquisición y almacenamiento | **Hecha**; resiliencia verificada con `scripts/fase2_resilience.sh`. Ver [`docs/fase2-gateway.md`](docs/fase2-gateway.md) |
| 3 | Eventos y alarmas | **Hecha**; fallos inyectados con `scripts/fase3_alarms.sh` (2 ejecuciones OK). Ver [`docs/fase3-alarmas.md`](docs/fase3-alarmas.md) |
| 4 | Interfaz web en tiempo real | Pendiente |
| 5 | Pruebas de integración y de fallo | Pendiente (hay pruebas unitarias de decodificación) |
| 6 | Medidas y documentación final | Pendiente |

## Arranque rápido

Requisitos: Docker y Docker Compose. Python 3 solo para las pruebas unitarias del host (sin dependencias).
Los datos se pueden ver con `docker compose exec timescaledb psql -U lab -d lab` (consultas de ejemplo en `docs/fase2-gateway.md`).

```bash
docker compose up -d --build     # primera vez: construye 3 imágenes
scripts/smoke.sh                 # pruebas unitarias + salud + un dato real por protocolo + datos en la BD
scripts/fase2_resilience.sh      # (opcional, unos minutos) provoca caídas y comprueba la recuperación
scripts/fase3_alarms.sh          # (opcional, 4-5 min) inyecta fallos y comprueba que las alarmas salen y se cierran
docker compose logs -f           # ver qué hacen los simuladores
docker compose down              # parar (añade -v para borrar también la base de datos)
```

Los valores por defecto sirven tal cual. Para cambiar puertos o la aceleración del tiempo, copia
`.env.example` a `.env`.

## Qué se levanta

| Servicio | Qué es | Puerto en el host |
|---|---|---|
| `modbus-plc` | "PLC" Modbus TCP (dispositivo `modbus-plc`, unit id 1); escucha en el 502 dentro del contenedor | `127.0.0.1:5020` |
| `opcua-station` | Servidor OPC UA, `opc.tcp://127.0.0.1:4840/lab/pumping-station` | `127.0.0.1:4840` |
| `mosquitto` + `mqtt-sensors` | Broker MQTT y sensores que publican (dispositivo `mqtt-sensors`) | `127.0.0.1:1883` |
| `timescaledb` | PostgreSQL 17 + TimescaleDB (usuario/BD `lab`) | `127.0.0.1:5433` |
| `gateway` | Lee los tres protocolos, normaliza y guarda en TimescaleDB; reintenta solo | — (sin puerto) |

Cada simulador ejecuta **su propia instancia** del mismo modelo de planta (`simulators/common/plant.py`),
con semillas distintas: son tres dispositivos independientes con las mismas variables, no una sola planta
vista por tres protocolos. Así el gateway de la fase 2 tiene que normalizar fuentes distintas.

El tiempo está acelerado (`SIM_TIME_SCALE=60`: 1 s real = 60 s simulados). Con eso, el intervalo entre dos
arranques de bomba es de unos 3 minutos reales: entre 163 y 205 s en las tres semillas, medido ejecutando el
modelo con tick de 0,5 s (4 arranques por semilla; es una medida del modelo, no de los contenedores).

### Variables

| Variable | Unidad | Notas |
|---|---|---|
| `level` | % | Nivel del depósito |
| `pressure` | bar | Presión de impulsión |
| `temperature` | °C | Temperatura del agua |
| `flow_in` | m³/h | Caudal de entrada |
| `pump_running` | bool | Estado de la bomba |
| `setpoint` | % | Nivel de arranque de la bomba (escribible; se satura entre 40 y 95) |
| `auto_mode` / `pump_command` | bool | Modo automático / orden manual de marcha (escribibles) |

Control: en automático la bomba arranca al llegar al `setpoint` y para al bajar del 30 % (histéresis).
En manual sigue `pump_command`. Una protección contra marcha en seco para la bomba por debajo del 5 %.

### Modbus TCP (`modbus-plc`, unit id 1)

Direcciones en base 0, como viajan en el PDU. La codificación está en `simulators/modbus_sim/registers.py`
y tiene pruebas.

| Tabla (función de lectura) | Dir. | Variable | Codificación |
|---|---|---|---|
| Coils (01; escritura 05/15) | 0 | `auto_mode` | 0/1, lectura/escritura |
| | 1 | `pump_command` | 0/1, lectura/escritura |
| Discrete inputs (02) | 0 | `pump_running` | 0/1 |
| Input registers (04) | 0 | `level` | uint16, % × 10 |
| | 1 | `pressure` | uint16, bar × 100 |
| | 2 | `temperature` | int16 en complemento a 2, °C × 10 |
| | 3–4 | `flow_in` | float32 IEEE 754, orden de palabras ABCD (alta primero) |
| Holding registers (03; escritura 06/16) | 0 | `setpoint` | uint16, % × 10, lectura/escritura |

Un unit id distinto de 1 responde con la excepción `0x0B`; una dirección fuera del mapa, con `0x02`.

### OPC UA (`opcua-station`)

Namespace `urn:lab:pumping-station`. Bajo `Objects/PumpingStation`: `Level`, `Pressure`, `Temperature`, `FlowIn`
(Double), `PumpRunning` (Boolean), y escribibles `Setpoint` (Double), `AutoMode` y `PumpCommand` (Boolean).
Solo modo `NoSecurity`. Las lecturas traen `StatusCode` y `SourceTimestamp`.

### MQTT (`mqtt-sensors`)

Prefijo `lab/mqtt-sensors/`. Telemetría en JSON `{"value", "unit", "ts"}` con QoS 1 cada 2 s:
`level`, `pressure`, `temperature`, `flow_in`. `pump_running` va retenido. `status` es `online`/`offline`
retenido; `offline` lo publica el broker mediante Last Will si el publicador cae sin cerrar la conexión.

## Estructura

```
docker-compose.yml        # los 6 servicios, con healthchecks
mosquitto/mosquitto.conf
simulators/
  common/plant.py         # modelo de planta (sin dependencias)
  modbus_sim/             # server.py, registers.py (mapa + codificación), check.py, Dockerfile
  opcua_sim/              # server.py, check.py, Dockerfile
  mqtt_sim/               # publisher.py, check.py, Dockerfile
  tests/                  # unittest de decodificación y del modelo de planta
gateway/                  # gateway de adquisición (Python): fuentes, modelo común, almacén, pruebas
scripts/smoke.sh          # verificación rápida: pruebas, salud, un dato por protocolo, datos en la BD
scripts/fase2_resilience.sh  # para y reinicia fuentes y BD; comprueba la recuperación en la base de datos
scripts/fase3_alarms.sh   # inyecta fallos (nivel alto, caídas, sensor colgado) y comprueba las alarmas en la BD
labs/fase1/              # ejercicios manuales por protocolo + capture.sh / decode.sh (TShark en contenedor)
docs/fase1-protocolos.md  # los tres protocolos explicados con las capturas anotadas
docs/fase2-gateway.md     # diseño del gateway, calidad por protocolo, límites
docs/fase3-alarmas.md     # motor de alarmas: reglas, ciclo de vida, resultados de la inyección de fallos
docs/capturas/            # .pcapng (abribles con Wireshark) y la salida de cada ejercicio
docs/bitacora.md          # qué se hizo, qué falló y cómo se verificó
```

Las pruebas unitarias se ejecutan con: `cd simulators && python3 -I -m unittest discover -s tests -t .`

## Decisiones

- **Un healthcheck por protocolo, no por puerto.** Cada simulador trae un `check.py` que lee un dato con un
  cliente real; "healthy" significa que el protocolo responde, no que el puerto está abierto.
- **Puertos solo en `127.0.0.1`.** Ni Modbus, ni OPC UA, ni MQTT tienen autenticación aquí.
- **API nativa `SimDevice` de pymodbus.** Las clases clásicas (`ModbusDeviceContext`, `ModbusSequentialDataBlock`)
  están marcadas como obsoletas y se eliminan en la v4.
- **Versiones fijadas** (verificadas el 2026-12-13): `pymodbus 3.16.3`, `asyncua 2.2.0`, `paho-mqtt 2.2.0`,
  `timescale/timescaledb:2.32.3-pg17`, `eclipse-mosquitto:2.1.4-alpine`, `python:3.12-slim`.
- **Modbus en el puerto 502 dentro del contenedor**, publicado como 5020 en el host. Wireshark decide
  consulta/respuesta por el puerto estándar; en el 5020 lo marcaba todo como "no clasificable".
- **Código en inglés, documentación en español.**

## Límites reconocidos

- Son simuladores: sin PLC, sin dispositivos reales, sin ruido eléctrico ni latencias de campo.
- La planta es un modelo simplificado, no hidráulica real. Los valores son plausibles, no físicos.
- Los simuladores **no guardan estado**: al reiniciarlos, el proceso vuelve a empezar.
- Sin seguridad: OPC UA en `NoSecurity`, MQTT anónimo y sin TLS, Modbus sin autenticación (como el protocolo).
  Solo es aceptable porque todo está ligado a `127.0.0.1`.
- Modbus: los coils y entradas discretas se guardan en una palabra de 16 bits; una lectura de un bit
  dentro de esa palabra pero fuera del mapa devuelve 0 en lugar de excepción.
- La contraseña de la base de datos tiene un valor de desarrollo por defecto; es solo para uso local.

## Verificación

Se ha comprobado, con el comando `scripts/smoke.sh` y pruebas manuales el 2026-12-13:

- 25 pruebas unitarias en verde (codificación escala/signo/float32 y orden de palabras, histéresis, límites).
- Los 5 servicios llegan a `healthy`; los 4 puertos responden desde el host.
- Modbus: lecturas de las 4 tablas; escritura con funciones 05, 06 y 15; la consigna se satura
  (150 → 95) y la orden manual llega al proceso (la bomba arranca y la presión sube).
- OPC UA: lectura con calidad y marca de tiempo, suscripción (7 notificaciones en 3,2 s con un intervalo
  de 500 ms), escritura saturada de `Setpoint` y rechazo de escritura en `Level` (`BadNotWritable`).
- MQTT: `kill -9` del publicador → el broker publica `offline` (Last Will); al reiniciar vuelve `online`.
- TimescaleDB 2.32.3 instalado y activo.

Fase 1 (2026-12-13): ejercicios manuales de los tres protocolos con captura de tráfico por TShark 4.6.9 (en contenedor);
los bytes de las tramas Modbus se decodificaron a mano y coinciden con el código. Detalle en `docs/fase1-protocolos.md`.

Fase 2 (2026-12-13): `scripts/fase2_resilience.sh` pasa completo. Se paran y reinician el PLC Modbus, el servidor OPC UA,
los sensores MQTT (`kill -9`), el broker y la base de datos (20 s); en cada caso se comprueba en la base de datos que se
registra la caída (`no_comm`), los demás dispositivos siguen recibiendo datos, el gateway es el mismo proceso sin
reinicios, y tras volver hay datos en vivo y (BD) 0 muestras descartadas. 44 pruebas unitarias del gateway.

Fase 3 (2026-12-13): `scripts/fase3_alarms.sh` pasó completo en 2 ejecuciones seguidas. Se fuerza un nivel alto por Modbus
(histéresis comprobada: abre a ~91 %, cierra a ~85 %), se para el servidor OPC UA (`comm_loss` a los 5 s), se reinicia el
gateway con una alarma activa (se restaura y se cierra sola) y se cuelgan los sensores MQTT con `docker pause`
(`stale` primero y `comm_loss` después). 81 pruebas unitarias del gateway; 8 mutaciones deliberadas del motor, todas detectadas.
Quedan solo con pruebas unitarias: `level_low`, `pressure_high`, `temperature_high` y `stale` de Modbus.

Lo que **no** está verificado todavía: ningún cliente externo ajeno a las librerías de Python (UaExpert u otro cliente
OPC UA gráfico) ni Wireshark con interfaz gráfica. Las capturas `.pcapng` están en `docs/capturas/` para abrirlas.
