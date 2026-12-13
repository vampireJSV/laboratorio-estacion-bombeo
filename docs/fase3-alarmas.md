# Fase 3 — Eventos y alarmas

El gateway incorpora un motor de alarmas (`gateway/gateway/alarms.py`) que evalúa cada dato a medida que llega.
Es lógica pura, sin red ni base de datos, y por eso se prueba sin esperas con tiempo simulado.

> Es un laboratorio con simuladores. Los límites y tiempos son decisiones razonadas para este escenario ficticio,
> no valores de ninguna instalación real.

## Qué detecta

### 1. Umbrales con histéresis y retardo de entrada

| Regla | Variable | Se abre si… | Se cierra si… | Severidad |
|---|---|---|---|---|
| `level_high` | nivel | ≥ 90 % durante 3 s | ≤ 85 % | critical |
| `level_low` | nivel | ≤ 15 % durante 3 s | ≥ 20 % | warning |
| `pressure_high` | presión | ≥ 6,0 bar durante 3 s | ≤ 5,5 bar | critical |
| `temperature_high` | temperatura | ≥ 30 °C durante 10 s | ≤ 28 °C | warning |

- **Histéresis:** el límite de cierre está separado del de apertura. Un valor que oscila alrededor de 90 % no hace
  que la alarma se abra y se cierre continuamente; para cerrarla tiene que bajar de verdad hasta 85 %.
- **Retardo de entrada:** un pico más corto que `on_delay_s` no alarma. El reloj se reinicia si el valor vuelve a normal.
- **Solo datos fiables:** únicamente las muestras de calidad `good` abren o cierran umbrales. Si el dato pasa a `bad`
  o `no_comm`, una alarma **ya activa se mantiene**: no se puede afirmar que el problema haya desaparecido.
- Los límites están elegidos fuera del rango normal del simulador (nivel 30–70 %, presión ~0,8 / ~4,5 bar,
  temperatura 16–23 °C) y viven en `config.py` como datos.

### 2. Pérdida de señal, en dos niveles

| Regla | Ámbito | Se abre si… | Se cierra si… |
|---|---|---|---|
| `comm_loss` | dispositivo (`variable = '*'`) | conexión caída más de **5 s** | la comunicación se restablece |
| `stale` | variable | sin dato **válido** durante más de 5 s (Modbus) o 10 s (MQTT), con el dispositivo conectado | llega un dato válido |

- **Un microcorte no alarma.** `comm_loss` espera 5 s antes de abrirse.
- **Sin duplicar avisos.** Si el dispositivo cae, las alarmas `stale` de sus variables se cierran como *"superada por
  pérdida de comunicación"* y manda `comm_loss`. Mientras está caído no se abren `stale` nuevas.
- **OPC UA queda excluido de `stale` a propósito.** Solo avisa de cambios: una variable que no cambia no envía nada
  y eso es normal (hallazgo de la fase 2). Para OPC UA, la pérdida de señal se detecta por el estado de la conexión.
  Es una decisión que depende de cómo se comporta *este* simulador; en un servidor real con suscripciones sin
  `heartbeat` habría que valorarla otra vez.
- Los datos `bad` **no cuentan como frescos**: una fuente que responde pero solo con valores inválidos acaba en `stale`.
- Tras reconectar hay un **periodo de gracia**: el temporizador de "sin dato" se reinicia, para no alarmar por el
  tiempo que estuvo caído.

### 3. Cambios de estado (no son alarmas)

`pump_running` y `auto_mode` generan un **evento de proceso** cuando cambian (`process_events`: valor anterior y nuevo).
El primer valor observado no es un evento. Si el cambio se observa tras una pérdida de comunicación, el evento lo
indica en `detail`, porque la hora registrada es la de cuando se vio, no necesariamente la del cambio real. Las
muestras `uncertain` (p. ej. un mensaje MQTT retenido) no cuentan como estado.

## Ciclo de vida y persistencia

Cada alarma es una fila de `alarms`: `opened_ts`, `cleared_ts`, `opened_value`, `cleared_value`, `severity`, `detail`.
Un **índice único parcial** impide dos alarmas activas iguales `(dispositivo, variable, regla)`, lo que hace idempotente
la apertura si hay que reenviar un lote tras un fallo de la base de datos. El cierre repetido no modifica nada.

Al arrancar, el gateway **restaura las alarmas activas** desde la base de datos. Las fuentes y la base de datos se
conectan en paralelo, así que puede ocurrir que un dispositivo se declare conectado *antes* de la restauración; en ese
caso la `comm_loss` restaurada se cierra al reconciliar. Ese caso estaba mal en el primer diseño y se corrigió con una
prueba que lo reproduce (ver bitácora).

## Consultas útiles

```sql
-- Alarmas activas ahora
select device, variable, rule, severity, opened_ts, opened_value, detail from alarms where state = 'active';

-- Historial de alarmas con su duración
select device, variable, rule, severity, opened_ts, cleared_ts, cleared_ts - opened_ts as duracion
from alarms order by opened_ts desc;

-- Cambios de bomba
select ts, device, old_value, new_value, detail from process_events where variable = 'pump_running' order by ts desc;
```

## Cómo se ha verificado

- **Pruebas unitarias:** `cd gateway && python3 -I -m unittest discover -s tests -t .` (histéresis, retardos, microcortes,
  `stale`, estados, restauración, aislamiento de fallos del motor).
- **Pruebas de mutación manuales** sobre una copia: se introdujeron 8 errores deliberados (sin histéresis, sin retardo,
  sin deduplicar, contar `bad` como fresco, evaluar datos no fiables, ignorar la restauración, sin periodo de gracia,
  `comm_loss` sin retardo) y las pruebas detectaron los 8.
- **Prueba de extremo a extremo** `scripts/fase3_alarms.sh`: inyecta fallos reales y comprueba en la base de datos
  (resultados abajo).

## Resultados de la prueba de extremo a extremo

`scripts/fase3_alarms.sh` se ejecutó **dos veces seguidas y pasó entera las dos** (226 s y 274 s medidos desde que se fuerza el modo manual hasta el último cierre; el depósito tardó 86 s y 133 s en llegar a 90 %,
dependiendo del nivel de partida). Cada fallo
es una acción realista sobre los simuladores y cada afirmación se comprueba consultando la base de datos.

| Escenario | Cómo se provoca | Qué se comprobó | Medido (1.ª / 2.ª ejecución) |
|---|---|---|---|
| **A. Nivel alto** | Se pone el PLC en manual con la bomba parada por Modbus (el depósito se llena solo) | `level_high` se abre, `critical`; sigue activa dentro de la banda de histéresis; se cierra al vaciarse; una sola alarma (sin parpadeo); otros dispositivos sin alarmas; eventos de proceso de `auto_mode` y de arranque de bomba | abierta a 91,0 / 91,1 %; cerrada a 84,7 / 84,9 % (límite de cierre: 85); 8 muestras en la banda 85–90 mientras estuvo activa |
| **B. Pérdida de comunicación** | `docker stop` del servidor OPC UA | `comm_loss` se abre tras el retardo, no antes; no hay `stale` en OPC UA; se cierra al volver | 5,0 / 5,1 s tras la caída (retardo configurado: 5 s) |
| **C. Persistencia** | Alarma activa → se para el gateway → el dispositivo vuelve mientras el gateway está parado → se arranca el gateway | La alarma sigue activa con el gateway parado; al volver, el motor la restaura y la **cierra sola**; sin filas duplicadas | 1 fila |
| **D1. Sensor colgado** | `docker pause` de los sensores MQTT durante ~12 s (la conexión sigue abierta, no publican) | 5 alarmas `stale` (una por variable); se cierran al volver los datos; **no** hay `comm_loss`: es un sensor colgado, no una desconexión | 5 abiertas y 5 cerradas |
| **D2. Sensor colgado largo** | Igual, pero sin liberar hasta que el broker lo da por muerto | Primero `stale`; al vencer el keep-alive el broker publica el Last Will → `comm_loss`; las 5 `stale` se cierran como *superadas*; todo se cierra al reconectar | `stale` a los ~10 s; superadas a los ~22 s; `comm_loss` ~6 s después |

D2 es el caso más informativo: muestra en la práctica por qué hay dos niveles de pérdida de señal. Mientras la conexión
sigue abierta el sistema lo ve como "un sensor que no manda datos" (`stale`); cuando el broker lo da por muerto pasa a
"dispositivo incomunicado" (`comm_loss`), y el segundo aviso sustituye a los cinco primeros en lugar de acumularse.

Todo el ensayo termina con **cero alarmas activas** y el gateway `healthy`.

## Límites reconocidos

- **Sin reconocimiento (ack)**, ni notificaciones, ni escalado. Las alarmas se abren, se registran y se cierran;
  la interfaz web (fase 4) las mostrará.
- **Sin alarmas condicionales** (p. ej. "presión baja *con la bomba en marcha*"): los umbrales son incondicionales.
- **Sin límites de tasa de variación** ni detección de valores congelados (una señal pegada a un valor, pero que sigue llegando).
- **Los umbrales son iguales para los tres dispositivos** y no se pueden cambiar en caliente: requieren reiniciar el gateway.
- **El motor vive en memoria.** Sobrevive a un reinicio gracias a la restauración desde la base de datos, pero no hay
  alta disponibilidad: con el gateway parado no se genera ninguna alarma.
- **Las aperturas y cierres se encolan** antes de escribirse; si la base de datos está caída mucho tiempo y la cola
  (10 000 eventos) se llena, se descartan los más antiguos.
- **Tiempos de detección:** hay hasta 1 s de granularidad (el reloj del motor es de 1 s) sumada a los retardos configurados.
- **La prueba de extremo a extremo depende de tiempos reales** (keep-alive del broker, retardos, reloj de 1 s). Ha pasado en
  las 2 ejecuciones hechas; no se ha medido su fiabilidad en muchas repeticiones.
- **No se han probado en extremo a extremo** `level_low`, `pressure_high`, `temperature_high` ni `stale` de Modbus: solo con
  pruebas unitarias. Los simuladores no ofrecen una forma realista de provocarlos sin añadir inyección de fallos.
