# Bitácora de trabajo con Claude Code

Registro de qué se delegó, qué falló y cómo se verificó. Es la materia prima del resumen final.
Los tiempos reales los anota la persona que ejecuta el proyecto: aquí solo se escribe lo medido.

**Cómo se midió el tiempo.** A partir de las marcas de tiempo de la conversación con Claude Code (13-12-2026, sesión de 16:24 a 19:08).
Por cada mensaje de la persona: *revisión* = tiempo entre que Claude termina de responder y la persona envía su siguiente mensaje
(la persona lo describe como el tiempo que pasó mirando la información y viendo el funcionamiento); *espera* = tiempo que Claude
estuvo trabajando. Los tramos se asignan a la fase según qué mensajes caen dentro; **precisión de ± 1–2 min por tramo**, y las fases
0–1 y 5–6 no se pueden separar porque no hay mensajes entre ellas. No incluye nada hecho fuera de la conversación (p. ej. antes de las 16:24) ni
lo que la persona haya mirado mientras Claude trabajaba.

**Papel de la persona en este proyecto.** No tomó decisiones de diseño: las propuso y tomó el agente (Claude Code). La persona usó el
laboratorio como **experiencia de aterrizaje** sobre los protocolos industriales, los problemas de cohesión entre ellos, las piezas
técnicas necesarias para reunir la información (adquisición, normalización, almacenamiento, alarmas, interfaz) y el funcionamiento
básico del conjunto. Su trabajo fue **repasar lo construido para entenderlo**: cómo funciona, por qué se montó así y por qué se
comporta como se comporta. En cada fase, «Hecho / decidido a mano» recoge solo lo que consta de la persona: sus peticiones y lo que
revisó. **No se registra qué comandos ejecutó por su cuenta ni cuánto entendió de cada parte**, y no se debe suponer.

## Fase 0 — 2026-12-13

**Tiempo real dedicado:** ≈ 15 min de revisión + ≈ 11 min de espera (16:24–16:49)

### Delegado al agente
- Estructura del repositorio, `docker-compose.yml`, Dockerfiles y healthchecks.
- Modelo de planta, tres simuladores, mapa de registros Modbus y sus pruebas unitarias.
- Script de verificación `scripts/smoke.sh` y README.

### Hecho / decidido a mano
Sin decisiones de diseño propias. Repaso de lo creado (simuladores, mapa de variables, `docker compose`) para entender qué es cada pieza y por qué se montó así. No se registra qué ejecutó a mano.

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

**Tiempo real dedicado:** ≈ 12 min de revisión + ≈ 7 min de espera (16:49–17:07; incluye explicar la finalidad del proyecto y subir el repositorio)

### Delegado al agente
- Tres guiones de ejercicio (`labs/fase1/*_walkthrough.py`), `capture.sh` y `decode.sh`.
- Captura con TShark en un contenedor que comparte el espacio de red del servidor, sin instalar nada en el host.
- Lectura de las capturas, decodificación a mano de las tramas y redacción de `docs/fase1-protocolos.md`.

### Hecho / decidido a mano
Sin decisiones de diseño propias. Pidió que se explicara la **finalidad última** del proyecto («tengo que entender qué hacemos») y repasó los ejercicios por protocolo. Creó el repositorio en GitHub y lo subió la propia persona. No se registra si abrió las capturas en Wireshark ni qué ejecutó a mano.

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

**Tiempo real dedicado:** ≈ 3 min de revisión + ≈ 12 min de espera (17:07–17:22)

### Delegado al agente
- Diseño y código del gateway (`gateway/`): modelo común, reglas de calidad, decodificadores, tres fuentes, almacén
  con reintento y buffer, healthcheck, esquema SQL.
- 44 pruebas unitarias y el script de resiliencia `scripts/fase2_resilience.sh`.
- Documentación (`docs/fase2-gateway.md`).

### Hecho / decidido a mano
Sin decisiones de diseño propias. Repaso de cómo el gateway reúne tres protocolos distintos en un formato común y los guarda (la parte de **cohesión**). No se registra qué probó a mano.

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

**Tiempo real dedicado:** ≈ 3 min de revisión + ≈ 18 min de espera (17:22–17:43; incluye completar la bitácora pedida antes de la fase 4)

### Delegado al agente
- Diseño del motor de alarmas (`gateway/gateway/alarms.py`), reglas como datos en `config.py`, persistencia en el almacén,
  esquema SQL (`alarms`, `process_events`) y 37 pruebas nuevas (81 en total en el gateway).
- Script de inyección de fallos `scripts/fase3_alarms.sh` y `docs/fase3-alarmas.md`.

### Hecho / decidido a mano
Sin decisiones de diseño propias: los límites y retardos de las alarmas los fijó el agente. Pidió completar la bitácora antes de pasar a la fase siguiente. No se registra si probó algún escenario a mano.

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

## Fase 4 — 2026-12-13

**Tiempo real dedicado:** ≈ 10 min de revisión (de ellos ≈ 7 mirando el panel en funcionamiento y preguntando por él) + ≈ 21 min de espera (17:43–18:13)

### Delegado al agente
- Diseño y código de la interfaz: reparto en vivo (`gateway/live.py`), servidor HTTP de solo lectura (`gateway/web.py`),
  página con sinóptico SVG, matriz por protocolo, alarmas, histórico y registro (`gateway/static/`).
- 20 pruebas nuevas (101 en el gateway), ampliación de `scripts/smoke.sh`, `scripts/fase4_latency.py` y `docs/fase4-interfaz.md`.

### Hecho / decidido a mano
Sin decisiones de diseño propias. Pidió una interfaz «para ver todo gráficamente y entender mejor lo que está montado». Abrió el panel y preguntó si recoge los datos de todos los sensores, si se puede actuar sobre los elementos y por qué la bomba se muestra separada por protocolo. No se registra qué no entendió.

### Dónde falló el agente y cómo se detectó
1. **Apagado bloqueado por los clientes SSE (fallo real).** Al probar el servidor, un test se colgó. La causa: en Python 3.12,
   `Server.wait_closed()` espera a que se cierren *todas* las conexiones, y una conexión SSE no termina nunca por sí sola; con
   un navegador abierto el gateway no habría podido apagarse. *Arreglo:* `stop()` expulsa a los clientes antes de esperar,
   con tope de 3 s; cubierto por una prueba. (Mi primer test de esto también tenía una línea sin sentido que reescribí.)
2. **Captura "vacía" que parecía un fallo de la interfaz.** La primera captura mostraba el registro sin datos y perdí tiempo
   instrumentando el JavaScript. La causa era la herramienta: `--screenshot` de Chromium captura antes de que acaben las
   peticiones `fetch`. Con un navegador controlado por CDP, `/api/log` respondía a los 0,34 s. Se retiró toda la
   instrumentación de depuración (comprobado con `grep`) y se reconstruyó la imagen.
3. **Texto del manómetro solapado con el arco** (visible en la captura; no lo detectaba ninguna prueba). Corregido.
4. **Afirmaciones sin comprobar en mi primera versión del documento:** "se probó la base de datos caída" y "cuatro rutas".
   Antes de darlas por buenas las comprobé: se paró TimescaleDB con la interfaz abierta (el panel en vivo sigue; histórico y
   registro devuelven 503 en ~15 ms y se recuperan solos) y se contaron las rutas (seis).
5. **Importación perezosa de `psycopg`:** el host no tiene el paquete y los tests del servidor no podían importarlo; se movió
   dentro de la función de consulta para poder probar sin Docker.

### Hallazgos
- Con sondeo Modbus de 1 s el criterio "menos de un segundo" **se cumple pero al borde** (máx. 988 ms en 15 medidas): no se
  puede garantizar. OPC UA (suscripción de 500 ms) queda holgado (máx. 480 ms). El tramo gateway→navegador es ~1 ms.
- La matriz de calidad deja ver el comportamiento de cada protocolo: OPC UA solo envía cambios (edad "hace 90 s" en el modo)
  y MQTT llega con cadencia de 2 s.

### Cómo se validó
- 101 pruebas unitarias; `scripts/smoke.sh` (paso 7 nuevo, todo OK); `scripts/fase4_latency.py` (30 medidas).
- Capturas con Chromium headless controlado por CDP en tres situaciones: normal, OPC UA parado (alarma `comm_loss`,
  sinóptico velado, hueco en la gráfica) y TimescaleDB parada.
- **No verificado:** el JavaScript no tiene pruebas automáticas; no se ha probado en Firefox/Safari ni en móvil; el retardo
  no incluye el pintado del navegador; MQTT no se midió (no se le puede provocar un cambio).

## Fase 4b — Auditoría del flujo y datos en crudo — 2026-12-13

**Tiempo real dedicado:** ≈ 5 min de revisión + ≈ 14 min de espera (18:13–18:33; incluye el README)

**Origen:** petición tuya tras ver el panel: «necesito poder auditar el gateway y los datos en RAW […] necesito entender el flujo de los datos».
Hasta entonces el gateway descartaba lo recibido tras decodificarlo y solo guardaba el dato normalizado.

### Delegado al agente
- Diseño: tres capas de dato (cable / raw de aplicación / normalizado), tabla `raw_log` con retención de 24 h, página `/audit.html`.
- `gateway/rawinfo.py`, cambios en las tres fuentes, en el Hub (contadores), en el almacén y el servidor (`/api/stats`, `/api/trace`),
  `scripts/audit_wire.py`, 21 pruebas nuevas (122 en total) y `docs/auditoria-flujo.md`.

### Hecho / decidido a mano
Sin decisiones de diseño propias. Pidió poder **auditar el gateway y los datos en crudo** para entender el flujo de los datos, y preguntó si se guardaban las capturas de pantalla. No se registra si recorrió «seguir un dato» ni si lanzó `audit_wire.py` por su cuenta.

### Dónde falló el agente y cómo se detectó
1. **Riesgo de "veneno" en el almacén (previsto) y un fallo real hallado por una prueba.** Guardar la evidencia en `jsonb` implica que un
   `NaN` o un carácter NUL en un payload MQTT haría fallar la inserción **siempre**; con el reintento "al menos una vez" el lote malo
   se reencolaría para siempre y se pararía el guardado de mediciones. Mitigación: `json_safe` y escritura de la evidencia en una
   transacción aparte, sin reintento. La prueba que escribí para ello encontró un fallo real: sanee los valores pero **no las claves** de un diccionario.
2. **Error de JavaScript propio:** encadené `append()` (devuelve `undefined`) y el diagrama no se pintaba. Lo vi en la captura con un
   mensaje de error en la página, no por ninguna prueba (el JavaScript sigue sin pruebas automáticas).
3. **Una consulta de ejemplo que engañaba:** «mediciones sin evidencia» devolvía 9.885 y parecía un fallo grave. Eran filas anteriores a
   que existiera `raw_log`. Se cambió para contar solo desde que existe la tabla (resultado: 0).
4. **El paso 5 de «seguir un dato» decía "Pendiente" siempre:** comparaba la muestra más reciente con la BD y la BD siempre va ~1-3 s por
   detrás. Rediseñado: se contrasta la última fila guardada con la muestra que la página vio en directo con el mismo `ts`.
5. **Textos fuera de las cajas del diagrama** y una flecha que parpadeaba (MQTT publica cada 2 s): corregidos tras verlos en la captura.
6. **`audit_wire.py` falló con MQTT:** un segmento TCP puede llevar varias publicaciones y TShark las devuelve separadas por comas.
7. **Una comprobación que sale bien a la primera no es prueba de nada:** por eso `--selftest` falsea un valor y exige que se detecte
   (lo detecta: 1 diferencia de 24 comparaciones).

### Hallazgos
- Lo que el gateway registra como raw **coincide con el cable**: Modbus 40/40 y MQTT 26/26 idénticos (10 s de tráfico real).
- Retardo entre que el paquete pasa por la red y el gateway registra la muestra: mediana ≈ 0,4 ms (mismo equipo).
- El raw explica casos que antes eran opacos: el `uncertain` de MQTT tras cada reinicio es el mensaje **retenido** del broker; los `no_comm`
  traen el motivo de la caída.

### Cómo se validó
- 122 pruebas unitarias; `scripts/smoke.sh` (comprueba `/audit.html`, `/api/stats` y que toda medición reciente tiene evidencia);
  `scripts/audit_wire.py` (+ `--selftest`); capturas con Chromium (CDP) de la página en funcionamiento.
- **No verificado:** OPC UA contra el cable; el JavaScript sin pruebas automáticas; el crecimiento de `raw_log` es una extrapolación lineal
  de 4,7 min (≈ 0,6 GB/día), no una medida de 24 h; la evidencia no es un registro inmutable ni caduca nunca (caduca a las 24 h).


## Fase 5 — Pruebas de integración y de fallo — 2026-12-13

**Tiempo real dedicado:** ≈ 4 min de revisión + ≈ 32 min de espera en total para las fases 5 y 6 (18:33–19:08). **No hay mensajes entre ellas**, así que no se puede repartir; en la espera cuenta también el ejecutor completo de pruebas (13 min) y la prueba desde un clon limpio

### Delegado al agente
- `scripts/test_all.sh` (ejecutor único con resumen y código de salida), `scripts/ui_check.mjs` (prueba de navegador del panel y de la
  página de auditoría, con control negativo), `gateway/tests/test_config_alarms.py` (reglas de alarma tal como están en `config.py`),
  escenarios E y F de `fase3_alarms.sh` y `docs/fase5-pruebas.md`.

### Hecho / decidido a mano
Sin decisiones de diseño propias. Pidió hacer las fases 5 y 6 «con commits separados». No se registra si ejecutó `scripts/test_all.sh` por su cuenta ni si provocó algún fallo a mano. La decisión de no tener CI fue del agente y queda como límite declarado.

### Dónde falló el agente y cómo se detectó
1. **Tres pruebas nuevas fallaron por errores míos, no del código:** un valor «neutro» (1,0) que en realidad disparaba `level_low`; una
   fuente Modbus declarada activa pero sin datos, que correctamente caduca; y `stale`, que es estrictamente mayor que N segundos (no
   «mayor o igual»). Se corrigieron las pruebas, no el código.
2. **El control negativo de la interfaz no detectaba un 404:** la página de prueba era un `data:` y desde ahí el navegador no puede
   llamar a `127.0.0.1`, así que la comprobación nunca llegaba a ejercitarse. Se rehízo desde una página del mismo origen.
3. **Una mutación que no mutaba nada:** un `sed` mal escrito no cambió el código y parecía una mutación «no detectada». Se descartó
   por ser un error de la prueba; las 6 mutaciones efectivas sí se detectaron.
4. **Atribuí mal una cifra:** al documentar la latencia tomé el resumen del segundo bloque del log (OPC UA, máx 494 ms) como si fuera el de Modbus. Lo detecté al releer el log antes de dar la cifra por buena; Modbus fue 971 ms.
5. **Mi propia comprobación de «hecho» fallaba antes de empezar:** al esperar el fin del ejecutor busqué la palabra `RESULTADO` en la
   salida, que también imprime `audit_wire.py` en una etapa intermedia; la espera terminó antes de tiempo. Corregido buscando la línea final exacta.

### Hallazgos
- La ejecución completa (10 etapas) pasa en ≈ 13 min; la rápida (7 etapas), en ≈ 2 min.
- La latencia Modbus queda **al borde de 1 s** en las dos ejecuciones (máx 988 y 971 ms; la mediana pasó de 294 a 531 ms). No se puede afirmar «siempre < 1 s». OPC UA: máx 480 y 494 ms.
- `pressure_high` y `temperature_high` **no se pueden provocar** con los simuladores: solo tienen prueba unitaria sobre la configuración real.

### Cómo se validó
- Ejecutor único en modo `--full`: 10 correctas, 0 fallidas, 0 omitidas, 803 s. 157 pruebas unitarias (25 + 132).
- Mutaciones de la configuración de alarmas: 6 efectivas, 6 detectadas. Controles negativos de la interfaz y del raw contra el cable.
- **No verificado:** que funcione en un CI real (no hay); repetibilidad del ejecutor completo (se ejecutó una vez entero); tasa de falsos
  fallos en una máquina cargada; OPC UA contra el cable; navegadores distintos de Chromium.

## Fase 6 — Medidas y documentación final — 2026-12-13

**Tiempo real dedicado:** ver Fase 5 (se pidieron y se hicieron juntas; ≈ 4 min de revisión + ≈ 32 min de espera en total)

### Delegado al agente
- `scripts/measure_resources.py` (CPU, memoria y ritmo de muestras con el método en el propio script), `docs/fase6-medidas.md`,
  actualización del README y la prueba de arranque «desde cero» en un clon limpio.

### Hecho / decidido a mano
Sin decisiones de diseño propias. No se registra si siguió el README desde cero por su cuenta (la prueba desde un clon limpio la hizo el agente). Queda pendiente su resumen para Arisnova, que escribe la propia persona.

### Dónde falló el agente y cómo se detectó
1. **Cifra mal atribuida (corregida en este commit):** en la documentación de la fase 5 puse «494 ms» como máximo de Modbus; era el de OPC UA. Se
   detectó al releer el log de la etapa antes de copiar las cifras a la fase 6. Modbus fue 971 ms.
2. **Una medida «sin clientes» imposible:** al medir ya había 2 clientes web abiertos (no míos). No se les cerró para no tocar el entorno;
   la medida se declara con ese contexto y el escenario B es «+3 clientes», no «con y sin».
3. **Una excepción en mi propio script de medida** (`/api/state` devuelve una lista, no un diccionario), vista en la primera ejecución.

### Hallazgos
- 19 variables, 17,5 muestras/s, 0 descartadas en dos ventanas de 99 s.
- Los 6 servicios suman ≈ 47 % de un núcleo y ≈ 301 MiB; el gateway, ≈ 4–6 % y ≈ 50 MiB.
- El README funciona desde un clon limpio con otros puertos (`up -d --build` + `smoke.sh` todo OK).

### Cómo se validó
- `scripts/measure_resources.py` (dos escenarios, 20 lecturas cada uno); clon limpio con `COMPOSE_PROJECT_NAME` y puertos alternativos, `smoke.sh`, `down -v`.
- **No verificado:** variabilidad entre ejecuciones de CPU/memoria (una ejecución por escenario); picos de 75–100 % en simuladores (real o ruido de `docker stats`);
  primera construcción sin caché de Docker; otra máquina o sistema operativo; lectura del README por una persona que no lo escribió.
