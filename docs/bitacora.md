# Bitácora de trabajo con Claude Code

Registro de qué se delegó, qué falló y cómo se verificó. Es la materia prima del resumen final.
Los tiempos reales los anota la persona que ejecuta el proyecto: aquí solo se escribe lo medido.

## Fase 0 — 2026-12-13

**Tiempo real dedicado:** _(a rellenar)_

### Delegado al agente
- Estructura del repositorio, `docker-compose.yml`, Dockerfiles y healthchecks.
- Modelo de planta, tres simuladores, mapa de registros Modbus y sus pruebas unitarias.
- Script de verificación `scripts/smoke.sh` y README.

### Hecho / decidido a mano
_(a rellenar: qué decisiones tomaste tú y qué revisaste línea a línea)_

### Dónde falló el agente y cómo se detectó
1. **API de pymodbus desactualizada.** El primer servidor Modbus usaba `ModbusSequentialDataBlock(0, …)`,
   que en 3.16 es una capa de compatibilidad obsoleta y falla al arrancar (`0 <= address < 65535`,
   porque internamente hace `address - 1`). *Detectado:* el contenedor se caía al arrancar. *Resuelto:*
   leyendo el código de la librería y reescribiendo sobre `SimDevice`/`SimData`.
2. **Escritura de coils perdida.** Con bloques separados, pymodbus guarda coils y entradas discretas
   empaquetados en palabras de 16 bits; el callback los trataba como bits sueltos. Leer tras
   `write_coil(1, True)` seguía devolviendo `False`. *Detectado:* prueba con un cliente real que escribe y
   vuelve a leer, no con un test unitario (el fallo está en la integración con la librería).
   *Resuelto:* empaquetado explícito (bit 0 = menos significativo) y comprobación de extremo a extremo
   (escribir el coil → la bomba arranca → sube la presión).
3. **Etiqueta de imagen inexistente.** `eclipse-mosquitto:2.1.4` devuelve 404; solo existe `2.1.4-alpine`.
   *Detectado:* consulta a la API de Docker Hub antes de fijar la versión.

### Cómo se validó
- Pruebas unitarias (`unittest`) de decodificación: escala, redondeo, saturación, complemento a 2,
  float32 con ambos órdenes de palabras, y el error clásico de leer un int16 como uint16.
- Clientes reales de cada protocolo contra los contenedores (pymodbus, asyncua, paho), incluyendo
  casos de error (unit id desconocido, dirección fuera de mapa, escritura en nodo de solo lectura).
- `kill -9` del publicador MQTT para comprobar el Last Will.
- `scripts/smoke.sh`.

### Pendiente de validar con herramientas externas (fase 1)
Wireshark (disectores de Modbus, OPC UA y MQTT) y un cliente OPC UA gráfico (UaExpert u otro).

## Fase 1 — 2026-12-13

**Tiempo real dedicado:** _(a rellenar)_

### Delegado al agente
- Tres guiones de ejercicio (`labs/fase1/*_walkthrough.py`), `capture.sh` y `decode.sh`.
- Captura con TShark en un contenedor que comparte el espacio de red del servidor, sin instalar nada en el host.
- Lectura de las capturas, decodificación a mano de las tramas y redacción de `docs/fase1-protocolos.md`.

### Hecho / decidido a mano
_(a rellenar: qué ejecutaste tú, qué abriste en Wireshark gráfico, qué entendiste y qué no)_

### Dónde falló el agente o la herramienta, y cómo se detectó
1. **Puerto Modbus no estándar.** Con el simulador en el 5020, TShark marcaba todas las tramas Modbus como
   *Unable to classify as query or response*. Probé `-d tcp.port==5020,mbtcp` y variantes (no hay preferencia de
   puerto en esta versión de Wireshark) sin éxito. *Resuelto:* el simulador pasó a escuchar en el 502 dentro del
   contenedor, publicado como 5020 en el host. Se comprobó que `nobody` puede enlazar el 502 y que el healthcheck
   sigue verde.
2. **Afirmaciones sin verificar en el primer borrador.** El documento presentaba los `PublishResponse` 66, 79, 87…
   como respuestas "cuando hay datos" y daba por hecho que el token de usuario era anónimo; ninguna de las dos cosas
   se había mirado en la captura. Al comprobarlas con TShark, la 66 resultó ser un `PublishResponse` **vacío** (0
   elementos; los datos empiezan en la 79). El token anónimo sí se confirmó. *Corregido en el documento.*
3. **Número de trama frágil.** Cada ejecución de `capture.sh` regenera la captura y cambia la numeración, así que
   las anotaciones solo valen para los ficheros versionados. Queda advertido en el documento.

### Hallazgos que condicionan la fase 2
- OPC UA anuncia el token `UserName` aun con política `None` (contraseña en claro).
- Los NodeId numéricos dependen del orden de creación: identificar por ruta de navegación o dar ids string.
- Modbus no trae marca de tiempo ni calidad; hay que derivarlas en el gateway.

### Cómo se validó
- Decodificación manual de bytes de la captura Modbus contrastada con `registers.py` (mismo float, mismos valores).
- Conteos y campos de OPC UA y MQTT extraídos con TShark (`-V`, `-T fields`), no leídos de memoria.
- Se reconstruyó y se repitió la captura Modbus tras el cambio de puerto; 0 tramas sin clasificar.

### Pendiente
- Abrir los `.pcapng` en Wireshark con interfaz gráfica y contrastar el simulador OPC UA con un cliente externo
  (UaExpert u otro). Es el único punto del criterio de la fase que no se cubrió con herramientas ajenas a Python.

## Fase 2 — 2026-12-13

**Tiempo real dedicado:** _(a rellenar)_

### Delegado al agente
- Diseño y código del gateway (`gateway/`): modelo común, reglas de calidad, decodificadores, tres fuentes, almacén
  con reintento y buffer, healthcheck, esquema SQL.
- 44 pruebas unitarias y el script de resiliencia `scripts/fase2_resilience.sh`.
- Documentación (`docs/fase2-gateway.md`).

### Hecho / decidido a mano
_(a rellenar: qué decisiones de diseño aprobaste o cambiaste; qué probaste tú sin el script)_

### Dónde falló el agente y cómo se detectó
1. **Falso fallo en mi propio script de pruebas.** La comprobación "hay rastro de la caída de la BD en los logs"
   falló aunque el gateway SÍ lo había registrado. Causa: `grep -q` cierra la tubería al primer acierto y, con
   `set -o pipefail`, `docker compose logs` termina por SIGPIPE y la condición se evalúa como falsa. *Detectado:* leí
   los logs reales del gateway en lugar de dar por bueno el resultado; la línea estaba ahí (`17:14:43 … base de datos no
   disponible`). *Resuelto:* se captura la salida antes de filtrarla. Moraleja: un test que falla puede estar mal él.
2. **Comportamiento incorrecto de diseño corregido antes de ejecutar.** El primer borrador de la fuente MQTT marcaba el
   dispositivo como caído al arrancar, lo que habría producido un `no_comm` falso en cada inicio normal. Se cambió por una
   vigilancia (solo si pasados 10 s nunca hubo contacto). Se corrigió al revisar el código, no con un test.
3. **Código enrevesado.** `plan_reads` salió con una lógica de `end` difícil de seguir; las pruebas pasaban. Se simplificó
   con la red de seguridad de las pruebas ya escritas.
4. **Una comprobación más débil de lo que parecía.** La comparación del decodificador Modbus del gateway con el del
   simulador se hizo sobre instantes distintos (~1 s de diferencia) y por tanto no es exacta; está dicho así en el
   documento en lugar de presentarla como prueba definitiva.

### Hallazgos
- Con OPC UA (solo cambios) "sin datos desde hace N s" no sirve para detectar pérdida de señal: condiciona la fase 3.
- La librería `asyncua` imprime una traza interna al cerrarse el servidor; es ruido, no un fallo del gateway.
- `docker compose` + `pipefail` + `grep -q`: cuidado con SIGPIPE en scripts de prueba.

### Cómo se validó
- `scripts/fase2_resilience.sh`: 5 escenarios de caída; se consulta la base de datos, no los logs, para cada afirmación
  (eventos, `no_comm` en todas las variables, datos en vivo de los demás, mismo proceso con `StartedAt` idéntico,
  filas dentro del hueco de la caída de la BD, 0 descartadas).
- 44 pruebas unitarias; verificación manual de valores en la base de datos.

## Fase 3 — 2026-12-13

**Tiempo real dedicado:** _(a rellenar)_

### Delegado al agente
- Diseño del motor de alarmas (`gateway/gateway/alarms.py`), reglas como datos en `config.py`, persistencia en el almacén,
  esquema SQL (`alarms`, `process_events`) y 37 pruebas nuevas (81 en total en el gateway).
- Script de inyección de fallos `scripts/fase3_alarms.sh` y `docs/fase3-alarmas.md`.

### Hecho / decidido a mano
_(a rellenar: qué límites y retardos aprobaste o cambiaste, y si pruebas algún escenario a mano)_

### Dónde falló el agente y cómo se detectó
1. **Alarmas "fantasma" tras reiniciar el gateway (fallo real de diseño).** Al diseñar la prueba de persistencia razoné que
   fuentes y base de datos se conectan en paralelo: si el dispositivo se declara `up` *antes* de que se restauren las
   alarmas activas, esa notificación (que no se repite) se pierde y la `comm_loss` restaurada quedaba **activa para
   siempre** con el dispositivo conectado. *Reproducido* con un guion de 6 líneas antes de arreglar nada. *Arreglo:*
   `restore(..., now)` reconcilia con el estado actual del dispositivo. Cubierto con 3 pruebas unitarias.
2. **Mi primera demostración del fallo estaba mal.** Llamé dos veces a `on_source_state("up")`, y el `Hub` real nunca lo
   hace (es idempotente); con eso el "fallo" no se reproducía. Lo detecté al ver que el resultado contradecía mi razonamiento
   y lo repetí con el comportamiento real.
3. **Un test mío con la expectativa equivocada** (esperaba 3 muestras, eran 2). El código estaba bien; se corrigió el test.
4. **Desconfianza ante los tests verdes a la primera.** Las 30 pruebas del motor pasaron sin fallar nunca, así que se
   introdujeron 8 errores deliberados en una copia (sin histéresis, sin retardo, sin deduplicar, `bad` como fresco, etc.):
   **las pruebas detectaron los 8**.
5. **Aislamiento de fallos añadido por previsión:** un error en la lógica de alarmas no debe interrumpir la adquisición.
   Las llamadas al motor desde el `Hub` están protegidas y hay una prueba con un motor que lanza excepciones.

### Decisiones de diseño que conviene poder defender
- **OPC UA excluido de la regla `stale`** porque solo avisa de cambios (hallazgo de la fase 2): su pérdida de señal se
  detecta por el estado de la conexión. En un servidor real habría que revisarlo.
- **Una alarma activa se mantiene si el dato pasa a `bad`/`no_comm`:** no se puede afirmar que el problema haya desaparecido.
- **`stale` y `comm_loss` no se acumulan:** la segunda sustituye a la primera ("superada por pérdida de comunicación").
- Cambios de estado como **eventos de proceso, no alarmas**.

### Cómo se validó
- 81 pruebas unitarias + 8 mutaciones detectadas.
- `scripts/fase3_alarms.sh`: 2 ejecuciones seguidas, ambas completas (A nivel alto, B pérdida de comunicación, C persistencia,
  D sensor colgado corto y largo). Cada afirmación se comprueba en la base de datos.
- Honestidad sobre el alcance: la prueba depende de tiempos reales y solo se ha repetido 2 veces; `level_low`,
  `pressure_high`, `temperature_high` y `stale` de Modbus solo están probados con pruebas unitarias.
