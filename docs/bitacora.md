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
