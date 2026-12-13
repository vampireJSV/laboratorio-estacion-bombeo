# Fase 6 — Medidas y verificación de la documentación

Todo se midió el 2026-12-13 en **una sola máquina** (6 núcleos, 11,7 GiB de RAM, Linux, Docker) con otros contenedores ajenos al
proyecto en marcha. Son medidas de este laboratorio con simuladores: **no son extrapolables a un sistema real ni a otra máquina**.

## Variables y ritmo de muestreo

| Medida | Resultado | Método |
|---|---|---|
| Variables | **19** (Modbus 7, OPC UA 7, MQTT 5) | `config.py`; `/api/state` devuelve 19 |
| Muestras guardadas | **17,5 por segundo** (1736 en 99 s; 1739 en 99 s) | Diferencia del contador `store.written` de `/api/stats` entre el inicio y el final de cada ventana; 0 descartadas |
| Periodo de sondeo Modbus | 1 s | `config.py` |
| OPC UA | Por cambio (suscripción) | — |
| MQTT | Cada 2 s por variable (publicación del simulador) | — |

## CPU y memoria

`python3 scripts/measure_resources.py 20 3`: 20 lecturas de `docker stats --no-stream` de los 6 contenedores del proyecto, una cada ≈ 3 s
(ventana de 99 s). CPU de Docker: 100 % = un núcleo completo. Memoria = uso del contenedor (en TimescaleDB incluye caché).

| Servicio | CPU media % | CPU máx % | Memoria media MiB |
|---|---:|---:|---:|
| gateway | 4,4 | 18,8 | 50,3 |
| timescaledb | 7,4 | 18,1 | 129,8 |
| opcua-station | 13,8 | 95,8 | 76,6 |
| mqtt-sensors | 9,7 | 76,3 | 23,4 |
| modbus-plc | 7,0 | 75,8 | 18,2 |
| mosquitto | 4,5 | 12,1 | 3,0 |
| **Total** | **≈ 47 (menos de la mitad de un núcleo)** | | **≈ 301** |

Con **3 clientes SSE adicionales** abiertos en `/api/stream` (curl; ventana de 99 s): gateway 6,3 % de CPU media (4,4 % antes) y
50,2 MiB (sin cambio apreciable), mismas 17,5 muestras/s, 0 descartadas. El total pasa de ≈ 301 a ≈ 303 MiB.

Cómo leerlo:
- **El gateway usa ≈ 50 MiB y ≈ 4–6 % de un núcleo** para 19 variables y 17,5 muestras/s con la evidencia raw incluida.
- Los **máximos (75–100 %) de los simuladores son picos aislados** entre 20 lecturas; con tan pocas lecturas no se puede decir si son reales o
  ruido de `docker stats` (que calcula la CPU entre dos lecturas separadas por poco tiempo). Por eso se dan medias y máximos por separado.
- Durante las dos ventanas ya había **2 clientes web abiertos** (navegadores de quien usa el laboratorio): no hay una medida «sin ningún
  cliente». «Con 3 adicionales» significa 5 en total.
- Es **una ejecución por escenario**: no se repitió para estimar la variabilidad entre ejecuciones. La diferencia de CPU entre A y B (p. ej.
  en `timescaledb` baja de 7,4 a 5,8) está dentro del ruido y **no demuestra** ningún efecto de los clientes salvo, quizá, en el gateway.
- No se midió con una carga mayor (más variables o menor periodo de sondeo), ni el tamaño en disco a largo plazo
  (la estimación de ≈ 0,6 GB/día de `raw_log` sigue siendo una extrapolación lineal de 4,7 min).

## Latencia

Medida de la fase 4/5 con `scripts/fase4_latency.py` (n = 15 por protocolo, relojes del mismo equipo).

| | Mín | Mediana | p95 | Máx |
|---|---:|---:|---:|---:|
| Modbus, ejecución de la fase 4 | 41 ms | 294 ms | 902 ms | **988 ms** |
| Modbus, ejecución completa de la fase 5 | 58 ms | 531 ms | 928 ms | **971 ms** |
| OPC UA, ejecución de la fase 4 | 6 ms | 150 ms | 443 ms | 480 ms |
| OPC UA, ejecución completa de la fase 5 | 45 ms | 221 ms | 374 ms | 494 ms |
| Tramo gateway → navegador (Modbus / OPC UA, fase 5) | | 0,7 / 2,0 ms | | 1,1 / 5,5 ms |

Con Modbus, el máximo queda **al borde de 1 s** en las dos ejecuciones (988 y 971 ms) y la mediana cambió de 294 a 531 ms: con sondeo de 1 s el
máximo teórico es ≈ 1 s + el tiempo de lectura, así que «menos de un segundo» se cumplió 15/15 las dos veces pero **no puede garantizarse**.
OPC UA, que avisa por cambio y no por sondeo, es más rápido y estable (máx ≈ 480–494 ms).

## ¿Puede otra persona levantarlo siguiendo el README?

Prueba «de cero» con el **README tal como está en el commit** (clon limpio del repositorio, no del directorio de trabajo):

1. `git clone` del commit de la fase 5 en un directorio vacío.
2. Un `.env` con otros puertos (15020, 14840, 11883, 15433, 18080) y `COMPOSE_PROJECT_NAME=cleanroom`, para convivir con el sistema en marcha.
3. `docker compose up -d --build`: **9 s** y los 6 servicios sanos tras ≈ 30 s más.
4. `scripts/smoke.sh`: **todo OK** (puertos alternativos, 19 variables, un dato por protocolo, datos en la BD con su evidencia, interfaz).
5. `docker compose down -v`: sin contenedores ni volúmenes residuales.

Limitaciones de esta prueba: el caché de capas de Docker ya existía en esta máquina, así que **los 9 s no representan una primera
construcción** (que descarga imágenes y paquetes); no se probó en otra máquina, otro sistema operativo ni sin Node/Chromium (la
interfaz sigue funcionando, solo se omiten las etapas de navegador del ejecutor); y la ha hecho quien escribió el README, no una
persona que lo lea por primera vez.
