# Fase 5 — Pruebas de integración y de fallo

Objetivo: que **una sola orden** ejecute todas las pruebas, diga qué pasó en cada una y devuelva un código de salida utilizable
(por una persona o por un CI). Y que cada prueba demuestre que **puede fallar**, no solo que pasa.

## Cómo se ejecuta

```bash
docker compose up -d --build        # el sistema tiene que estar en marcha y sano (6 servicios)
scripts/test_all.sh                 # modo rápido (por defecto): ~2 min
scripts/test_all.sh --full          # + latencia, resiliencia y alarmas: ~14 min
scripts/test_all.sh --up --quick    # arranca el sistema antes de probar
scripts/test_all.sh --list          # solo muestra las etapas
```

Código de salida: `0` si todo pasa, `1` si algo falla, `2` si se usa mal. Una etapa **omitida** (código 77: no hay Node 22 o Chromium)
se cuenta aparte y no es un fallo, pero **aparece como omitida en el resumen**; no se oculta. El detalle completo de cada etapa queda
en `.test-logs/NN-nombre.log` (ignorado por git) y el resumen en `.test-logs/resumen.txt`.

## Qué cubre cada etapa

| # | Etapa | Modo | Qué comprueba | Control negativo |
|---|---|---|---|---|
| 1 | Unitarias: simuladores | rápido | 25 pruebas: modelo de planta, mapa Modbus, escalado | — |
| 2 | Unitarias: gateway | rápido | 132 pruebas: buffer, normalización, calidad, alarmas, SSE, servidor web, raw, **configuración real de alarmas** | mutaciones de la configuración (ver abajo) |
| 3 | Smoke | rápido | 6 servicios sanos, un dato real por protocolo, filas recientes en la BD con su evidencia, interfaz web | — |
| 4 | Interfaz en navegador | rápido | Chromium sin pantalla: 15 comprobaciones del panel y 9 de la página de auditoría; detecta errores de JavaScript, recursos 404 y violaciones de la CSP | etapa 5 |
| 5 | Interfaz: control negativo | rápido | Las mismas comprobaciones **tienen que fallar** ante una página rota, un error JS y un 404 | — |
| 6 | Raw contra el cable | rápido | El gateway registra lo mismo que viaja por la red (TShark): Modbus y MQTT | etapa 7 |
| 7 | Raw: control negativo | rápido | Se falsea un valor y la comparación **tiene que** detectarlo | — |
| 8 | Latencia | completo | Escribe en el simulador y mide cuánto tarda en llegar a la interfaz (Modbus y OPC UA, n = 15) | falla si una medida pasa de 1,5 s |
| 9 | Resiliencia | completo | Para y reinicia cada fuente, el broker y la BD; comprueba en la BD la caída y la recuperación | — |
| 10 | Alarmas | completo | Seis escenarios con inyección de fallos (A–F), contrastados contra la BD | — |

### Escenarios de alarma (`scripts/fase3_alarms.sh`)

| | Escenario | Qué se provoca | Qué se exige |
|---|---|---|---|
| A | `level_high` | Subir el nivel por encima de 90 % | Se abre `level_high` y se cierra con histéresis |
| B | `comm_loss` | Parar el simulador Modbus | Alarma de comunicación a los ≈ 5 s; se cierra al volver |
| C | `stale` | Sensor MQTT que deja de publicar | Alarma de dato caducado y su cierre |
| D | Reinicio del gateway | Reiniciar con una alarma abierta | No se duplica ni aparece una alarma «fantasma» |
| E | `level_low` | Bajar el nivel por debajo de 15 % | Se abre `level_low` y se cierra con histéresis |
| F | Error de protocolo | Gateway con unit id equivocado (`MODBUS_UNIT_ID=2`) | Excepción Modbus 0x0B visible en `raw_log` y 7 alarmas `stale` |

E y F son nuevas en esta fase. F obligó a añadir `MODBUS_UNIT_ID` a `docker-compose.yml` (por defecto 1, sin cambio de comportamiento).
El script restaura el gateway con `docker compose up -d gateway` al terminar.

## Qué se añadió en la fase

- `gateway/tests/test_config_alarms.py`: prueba las reglas **tal como están en `config.py`** (umbrales, histéresis, retardos y severidad
  de `level_high`, `level_low`, `pressure_high`, `temperature_high`, y la regla `stale` de MQTT). Hasta ahora las pruebas usaban reglas
  construidas a mano en el propio test, así que un umbral mal escrito en la configuración real no las habría roto.
- `scripts/ui_check.mjs`: la **prueba automática del JavaScript**, que era el hueco declarado desde la fase 4.
- `scripts/test_all.sh`: el ejecutor único.
- Escenarios E y F en `fase3_alarms.sh`.
- `fase4_latency.py` ahora devuelve error si una medida llega a 1,5 s (antes solo imprimía).

## Resultado de la última ejecución completa (2026-12-13)

```
Etapa                                            Estado   Tiempo
Unitarias: simuladores                           OK           0s   25 pruebas
Unitarias: gateway                               OK           1s   132 pruebas
Smoke                                            OK          12s
Interfaz en navegador (JavaScript)               OK          27s
Interfaz: control negativo                       OK          35s
Raw del gateway contra el cable (TShark)         OK          17s
Raw contra el cable: control negativo            OK          12s
Latencia simulador -> interfaz                   OK          75s   15/15 < 1 s por protocolo (máx Modbus 971 ms, OPC UA 494 ms)
Resiliencia: caídas de fuentes, broker y BD      OK         129s
Alarmas: inyección de fallos (A-F)               OK         495s
10 correctas, 0 fallidas, 0 omitidas en 803 s
```

Total de pruebas unitarias: **157** (25 + 132).

## Cómo se comprobó que las pruebas pueden fallar

- **Mutaciones de la configuración:** se cambió a propósito cada umbral, histéresis, retardo y severidad de las reglas en `config.py`
  y se ejecutó `test_config_alarms.py`: **las 6 mutaciones efectivas fueron detectadas**. (Una séptima era un no-op por un error mío
  en el comando `sed` y no cuenta.)
- **Controles negativos en línea** (etapas 5 y 7): fuerzan el fallo y exigen que se detecte.
- Durante la escritura de `test_config_alarms.py` fallaron tres pruebas **por errores míos** (un valor de «neutro» que disparaba
  `level_low`; una fuente Modbus declarada activa pero sin datos, que caduca; y `stale`, que es estricto `>` N segundos, no `>=`). Se
  corrigieron las pruebas y no el código.

## Límites

- **No hay CI.** El ejecutor es un script local; no se ejecuta solo en cada cambio. El código de salida está pensado para engancharlo,
  pero no se ha hecho ni probado en un CI real.
- Las pruebas de integración necesitan Docker y el sistema en marcha; las etapas 4–5 necesitan Node 22+ y Chromium (Playwright);
  la 6–7, la imagen `nicolaka/netshoot`.
- **`pressure_high` y `temperature_high` no se pueden provocar con los simuladores** (la planta no llega a 6 bar ni a 30 °C): solo
  están cubiertas por `test_config_alarms.py`, no por el sistema completo.
- El JavaScript solo tiene la prueba de navegador (Chromium); no hay pruebas unitarias de funciones sueltas ni otros navegadores.
- OPC UA no se contrasta contra el cable (solo Modbus y MQTT).
- La latencia Modbus queda **al borde** del criterio en las dos ejecuciones (máx 988 y 971 ms): con sondeo de 1 s el máximo
  teórico es ≈ 1 s + lectura, así que «< 1 s» se cumple **sin garantía** y podría fallar en otra ejecución. El umbral de fallo de 1,5 s solo detecta regresiones claras.
- Las etapas 8–10 dependen de tiempos reales (espera de alarmas, reinicios); en una máquina muy cargada podrían dar falsos fallos. No se ha medido su tasa de falsos fallos con ejecuciones repetidas del ejecutor único; los escenarios A–D se ejecutaron varias veces por separado.
