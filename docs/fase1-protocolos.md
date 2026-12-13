# Fase 1 — Los tres protocolos a mano, con capturas anotadas

Todo lo de este documento sale de ejecutar ejercicios contra los simuladores y capturar el tráfico con
**TShark 4.6.9** (el motor de línea de comandos de Wireshark). Los números de trama se refieren a los
ficheros `.pcapng` de `docs/capturas/`, que se pueden abrir con Wireshark.

> Es un laboratorio con simuladores. Lo que aquí se describe de seguridad (firmado, cifrado, certificados)
> es conceptual salvo que se diga que se observó: el simulador solo ofrece el modo sin seguridad.

## Cómo reproducirlo

```bash
docker compose up -d --build
labs/fase1/capture.sh modbus      # o opcua, mqtt: ejecuta el ejercicio y captura el tráfico
labs/fase1/decode.sh modbus "mbtcp"                    # resumen filtrado de una captura
labs/fase1/decode.sh modbus "frame.number==9" -V       # detalle de campos de una trama
```

`tshark` corre en un contenedor que comparte el espacio de red del servidor; el cliente del ejercicio corre
en otro contenedor de la red de Compose, así que el tráfico es real (no loopback). No se instala nada en el host.
Cada ejecución regenera las capturas y **cambian los números de trama**: las anotaciones de abajo describen
los ficheros versionados en `docs/capturas/`.

| Protocolo | Ejercicio | Captura | Salida del ejercicio |
|---|---|---|---|
| Modbus TCP | `labs/fase1/modbus_walkthrough.py` | `docs/capturas/modbus.pcapng` (36 paquetes) | `modbus-ejercicio.txt` |
| OPC UA | `labs/fase1/opcua_walkthrough.py` | `docs/capturas/opcua.pcapng` (128 paquetes) | `opcua-ejercicio.txt` |
| MQTT | `labs/fase1/mqtt_walkthrough.py` | `docs/capturas/mqtt.pcapng` (238 paquetes) | `mqtt-ejercicio.txt` |

---

## 1. Modbus TCP

### Modelo de datos: cuatro tablas

| Tabla | Tipo | Acceso | Funciones | Aquí |
|---|---|---|---|---|
| Coils | bit | lectura/escritura | 01 leer · 05 escribir uno · 15 escribir varios | `auto_mode`, `pump_command` |
| Discrete inputs | bit | solo lectura | 02 leer | `pump_running` |
| Input registers | 16 bits | solo lectura | 04 leer | nivel, presión, temperatura, caudal |
| Holding registers | 16 bits | lectura/escritura | 03 leer · 06 escribir uno · 16 escribir varios | `setpoint` |

Un registro son 16 bits. Todo lo que no cabe en 16 bits (un float32, un entero de 32) ocupa dos registros, y
**el protocolo no dice en qué orden**: hay que leerlo en la documentación del equipo. Tampoco dice la escala
(¿décimas? ¿centésimas?) ni el signo. Eso vive en el mapa de registros del fabricante, no en la red.

El **identificador de unidad** (unit id) distingue dispositivos detrás de una misma pasarela TCP/serie.

### Anatomía de una trama (captura `modbus.pcapng`)

Una trama Modbus TCP = cabecera **MBAP** de 7 bytes + **PDU** (código de función + datos).

```
Trama 8 — consulta FC 04 (leer 5 input registers desde la dirección 0)
  00 02        identificador de transacción = 2 (lo copia la respuesta)
  00 00        identificador de protocolo = 0
  00 06        longitud = 6 (bytes que siguen: unit id + PDU)
  01           unit id = 1
  04           función 04: Read Input Registers
  00 00        dirección inicial = 0
  00 05        cantidad = 5

Trama 9 — respuesta
  00 02 | 00 00 | 00 0d | 01        MBAP: misma transacción, longitud 13, unit id 1
  04           función 04
  0a           10 bytes de datos (5 registros x 2)
  02 27        reg 0 = 551        -> nivel      55,1 %   (x10, uint16)
  00 4f        reg 1 = 79         -> presión    0,79 bar (x100, uint16)
  00 b5        reg 2 = 181        -> temperatura 18,1 °C (x10, int16)
  42 33 ce ea  regs 3-4          -> float32 0x4233CEEA = 44,95 m³/h (palabras en orden ABCD)
```

El mismo float leído con las palabras al revés (CDAB) daría −1 965 103 488: un valor absurdo pero perfectamente
"válido" para un `float32`. Por eso hay pruebas unitarias del orden de palabras
(`simulators/tests/test_registers.py`). El ejercicio imprime las dos lecturas para verlo.

### Las funciones, una a una

| Tramas | Qué hace | Bytes relevantes | Qué enseña |
|---|---|---|---|
| 4 / 6 | FC 03 leer consigna | resp. `01 03 02 02bc` → `0x02BC` = 700 → 70,0 % | `02` es el número de **bytes**, no de registros |
| 10 / 11 | FC 01 leer 2 coils | resp. `01 01 01 01` → un byte de datos `0x01` | Los bits van **empaquetados**: bit 0 = primer coil, el resto del byte rellena |
| 12 / 13 y 23 / 24 | FC 02 leer `pump_running` | resp. `01 02 01 00` y luego `01 02 01 01` | Entre ambas (2 s) se ordenó la marcha manual: la bomba pasó a `1` |
| 14 / 15 | FC 06 escribir consigna 80,0 % | `01 06 0000 0320` (`0x0320` = 800) | La respuesta es un **eco** exacto de la petición |
| 16 / 17 | FC 16 escribir 1 registro (75,0 %) | `01 10 0000 0001 02 02ee` | Lleva cantidad y byte count; la respuesta **no** devuelve los valores, solo dirección y cantidad |
| 18-21 | FC 05 escribir un coil | coil 0 OFF: `01 05 0000 0000`; coil 1 ON: `01 05 0001 ff00` | ON es `0xFF00` y OFF `0x0000`; cualquier otro valor es ilegal |
| 26 / 27 | FC 15 escribir 2 coils | `01 0f 0000 0002 01 01` (byte count 1, datos `0x01`) | Mismo empaquetado de bits; respuesta: dirección y cantidad |

### Excepciones

```
Trama 28 (consulta, unit id 7)  →  Trama 29:  07 84 0b
Trama 30 (consulta, dirección 10) → Trama 31:  01 84 02
```

Una respuesta de error es el código de función con el bit alto activado (`0x04 | 0x80 = 0x84`) seguido de un
código de excepción: `0x0B` *Gateway target device failed to respond* (aquí, unit id inexistente) y `0x02`
*Illegal data address*. Wireshark lo marca `Exception: Yes`.

### Cosas que se observaron y conviene recordar

- **No hay marcas de tiempo ni calidad** en Modbus. Quien lee tiene que poner la hora de lectura y deducir la
  calidad (¿hubo timeout? ¿excepción?). Es una decisión de diseño del gateway (fase 2).
- Modbus es **consulta-respuesta**: para saber si algo cambió hay que preguntar (*polling*). No hay avisos.
- **Puerto 502.** Wireshark clasifica "consulta" o "respuesta" por el puerto: con el simulador en el 5020 salía
  todo como *Unable to classify as query or response*. El simulador ahora escucha en el 502 dentro del contenedor
  (publicado como 5020 en el host). Con equipos reales en puertos no estándar pasaría lo mismo.
- Notación de direcciones: aquí base 0 (la del PDU). Algunos fabricantes documentan `40001` o `30001`; esa
  numeración empieza en 1 y lleva el tipo de tabla como prefijo. Confundir ambas es un error clásico de ±1.

---

## 2. OPC UA

### Conceptos

- **Espacio de direcciones**: árbol de **nodos**. Cada uno tiene un **NodeId** (`ns=2;i=2`: espacio de nombres 2,
  identificador numérico 2; también hay identificadores de tipo string, GUID u opaco) y una **clase**
  (Object, Variable, Method…). Una Variable tiene atributos: `Value`, `DataType`, `AccessLevel`…
- **Espacios de nombres**: `ns=0` es el estándar de la OPC Foundation. Los demás son del servidor; el cliente
  debe resolver el índice por la **URI** (`urn:lab:pumping-station`), porque el índice puede cambiar entre servidores.
- **Valor con contexto**: una lectura devuelve un `DataValue` = valor + `StatusCode` (calidad) +
  `SourceTimestamp` (cuándo lo midió la fuente) + `ServerTimestamp`. Es justo lo que Modbus no tiene.
- **Suscripción** y **elementos monitorizados**: el cliente crea una suscripción con un intervalo de publicación
  y le añade nodos; el servidor avisa solo cuando hay cambios, sin que el cliente pregunte.

### Qué pasó en la red (`opcua.pcapng`)

| Tramas | Mensaje | Qué ocurre |
|---|---|---|
| 4–12 | Hello / Acknowledge, OpenSecureChannel, **GetEndpoints**, CloseSecureChannel | **Primera conexión**, solo de descubrimiento: el cliente pregunta qué modos de seguridad ofrece el servidor y cuelga |
| 19–24 | Hello / Acknowledge, OpenSecureChannel | **Segunda conexión**, la de trabajo: establece un canal seguro (aquí con política `None`) |
| 25–28 | CreateSession, ActivateSession | Sesión de aplicación sobre el canal; se activa con un `AnonymousIdentityToken` (`PolicyId: anonymous`) |
| 29–60 | Read, TranslateBrowsePathsToNodeIds, Browse | Resolver `PumpingStation/Level` a NodeId, listar hijos, leer atributos |
| 61–62 | **CreateSubscription** | Pide intervalo de publicación **500 ms**, lifetime 10 000, keep-alive 900 |
| 67–77 | **CreateMonitoredItems** (x3) | Un elemento por nodo (`Level`, `Pressure`, `PumpRunning`), atributo `Value`, `SamplingInterval` 50 ms, `QueueSize` 0, modo *Reporting* |
| 65, 68, 81, 89… | **PublishRequest** | El cliente deja peticiones "colgadas" |
| 66 | **PublishResponse** vacío | Se contesta antes de que existan elementos monitorizados: `NotificationData` con 0 elementos |
| 79, 87… | **PublishResponse** con datos | El servidor las contesta cuando hay cambios (`DataChangeNotification`) |
| 117–122 | WriteRequest / WriteResponse | `Setpoint` = 82,5 y luego 70,0; `StatusCode` Good |

En total, 8 `PublishRequest` y 7 `PublishResponse`: el cliente siempre mantiene peticiones pendientes para que el
servidor pueda enviar sin esperar, y al cerrar queda una sin contestar. Ese patrón (*publish pipeline*) es lo que
convierte un protocolo de petición-respuesta en uno de notificaciones.

**Trama 79** (primer `PublishResponse` con datos, `SequenceNumber` 1): contiene un `DataChangeNotification` con los
valores iniciales; cada elemento trae `ClientHandle`, `Variant` de tipo `Double`, `StatusCode: Good`, `SourceTimestamp` y
`ServerTimestamp`. Las siguientes notificaciones llegan cada ~500 ms (en el ejercicio, 15 en 3 s con tres elementos).

### Seguridad: lo que se vio y lo que no

**GetEndpoints (trama 11)** devolvió un único endpoint con `MessageSecurityMode: None` y
`SecurityPolicyUri: …#None`, con dos tipos de token de usuario anunciados: `Anonymous` y `UserName`.

- Un servidor real puede ofrecer varios modos: `None`, `Sign` (firmado) y `SignAndEncrypt` (firmado y cifrado),
  cada uno con una **política** (algoritmos) y **certificados X.509** de aplicación que cada parte debe confiar.
  *Esto es conceptual: el simulador no lo ofrece y no se ha probado aquí.* Queda como ampliación opcional del plan.
- El `UserName` anunciado sin cifrado significa que una contraseña viajaría en claro: es la misma advertencia que
  imprime `asyncua` al arrancar (*password may get transferred in plaintext*). En un entorno real, ese token solo
  tiene sentido sobre un canal cifrado.
- Con `None` todo es legible en Wireshark, incluidos los valores. Con `SignAndEncrypt` no lo sería.

### Cosas que se observaron y conviene recordar

- Los **NodeId** del simulador son numéricos y los asigna la librería por **orden de creación**
  (`ns=2;i=2` … `i=9`). Si el servidor cambia el orden, cambian los ids. Para una configuración estable del gateway
  conviene resolver por **ruta de navegación** (`TranslateBrowsePathsToNodeIds`, tramas 33, 53, 63…) o dar NodeId
  de tipo string explícitos. Decisión pendiente para la fase 2.
- `ns=1` aparece como `urn:freeopcua:python:server`: es la URI de aplicación por defecto de la librería, no una
  decisión nuestra. Detalle cosmético a corregir.
- Un mismo cliente puede abrir **dos conexiones** (descubrimiento y trabajo), como se ve en las tramas 4 y 19.

---

## 3. MQTT

### Conceptos

- **Broker + publicar/suscribir.** Nadie habla directamente con nadie: los clientes publican en un **topic**
  (`lab/mqtt-sensors/level`) y el broker lo reenvía a quien esté suscrito. Los comodines: `+` (un nivel) y `#` (el resto).
- **QoS** (calidad de servicio), que se negocia **por cada salto** (publicador→broker y broker→suscriptor):
  0 *como mucho una vez* (sin confirmación), 1 *al menos una vez* (PUBLISH + PUBACK), 2 *exactamente una vez*
  (PUBLISH, PUBREC, PUBREL, PUBCOMP). El suscriptor recibe con el **menor** de los dos QoS.
- **Mensaje retenido**: el broker guarda el último mensaje de un topic y se lo entrega a todo suscriptor nuevo
  al suscribirse. Es la forma de tener "el último valor conocido" sin esperar a la siguiente publicación.
- **Last Will and Testament (LWT)**: el cliente deja en el CONNECT un mensaje que el **broker** publicará si el
  cliente desaparece sin enviar DISCONNECT.
- **Clean session** y **keep-alive**: el cliente fija cada cuánto confirmará que sigue vivo; el broker lo
  considera caído tras un margen sobre ese valor.

### Qué pasó en la red (`mqtt.pcapng`)

La captura incluye también tráfico de fondo: el publicador del simulador y el healthcheck del contenedor
(`healthcheck-mqtt-sensors`, cada 10 s). Los clientes del ejercicio se reconocen por su `Client ID` (`wt-…`).

**QoS 0, 1 y 2** (el suscriptor `wt-sub` pidió QoS 2 y el broker entregó cada mensaje con el QoS con que se publicó):

```
QoS 0   33  pub → broker  PUBLISH
        35  broker → sub  PUBLISH                         (sin confirmación)
QoS 1   38  pub → broker  PUBLISH   msgid=2
        40  broker → sub  PUBLISH   msgid=1
        42  broker → pub  PUBACK    msgid=2
        43  sub → broker  PUBACK    msgid=1
QoS 2   44  pub → broker  PUBLISH   msgid=3
        45  broker → pub  PUBREC    msgid=3
        46  pub → broker  PUBREL    msgid=3
        47  broker → sub  PUBLISH   msgid=2
        48  broker → pub  PUBCOMP   msgid=3
        49  sub → broker  PUBREC    msgid=2
        50  broker → sub  PUBREL    msgid=2
        51  sub → broker  PUBCOMP   msgid=2
```

Dos cosas se ven aquí: QoS 2 cuesta cuatro mensajes por salto frente a dos de QoS 1, y los **identificadores de
mensaje son independientes en cada conexión** (el mismo mensaje es `msgid=2` hacia el broker y `msgid=1` hacia el
suscriptor).

**Retenido** (tramas 66, 76 y 79): el publicador envía `PUBLISH` con `Retain: Set` (66). Un cliente nuevo
(`wt-late`) conecta y se suscribe (76) y **sin que nadie publique de nuevo** el broker le envía el mensaje (79) con
la bandera de retenido activada, que en este sentido indica "viene del almacén, no es en vivo".

**Last Will** (tramas 103, 120, 121, 128): el `CONNECT` de `wt-mortal` (103) lleva `Will Flag: Set`, topic
`lab/walkthrough/estado`, mensaje `offline (LWT)` y `Keep Alive: 5`. Publica `online` (120, que el broker reenvía en 121).
El cliente cierra el socket **sin enviar DISCONNECT** (no hay ningún `DISCONNECT` de ese puerto en la captura) y el
broker publica entonces el testamento al suscriptor `wt-watch` (128).

**Telemetría del simulador**: `PUBLISH` con cabecera `0x32` (tipo 3, QoS 1, sin retener) y cuerpo JSON
`{"value": 63.55, "unit": "%", "ts": "…"}`. El payload de MQTT **no tiene estructura impuesta**: formato, unidades
y marca de tiempo son convención del que publica (por eso existen especificaciones como Sparkplug B, no
implementada aquí).

### Cosas que se observaron y conviene recordar

- **MQTT v3.1.1** (la versión que usa `paho` por defecto aquí); la v5 añade propiedades, códigos de razón, etc.
- Sin autenticación ni TLS en este laboratorio: todos los payloads son legibles en la captura.
- La marca de tiempo (`ts`) la pone el publicador; el broker no añade ninguna. Hay que validarla en el gateway.
- Para "¿está vivo el sensor?" no basta con la ausencia de mensajes: se combina `status` retenido + LWT
  (comprobado en la fase 0) con la propia llegada de telemetría.

---

## 4. Tres modelos de adquisición, tres decisiones para la fase 2

| | Modbus TCP | OPC UA | MQTT |
|---|---|---|---|
| ¿Quién inicia? | El cliente pregunta (*polling*) | El cliente se suscribe; el servidor avisa | El dispositivo publica |
| Marca de tiempo | No (la pone el lector) | Sí (`SourceTimestamp`) | Solo si va en el payload |
| Calidad del dato | No (se deduce de errores/timeouts) | Sí (`StatusCode`) | No |
| Semántica/unidades | Fuera de banda (mapa de registros) | En el modelo de información | Convención del publicador |
| Detección de fuente caída | Timeout o excepción | Fallo de sesión/suscripción | LWT + silencio |

Consecuencias para el modelo común `dispositivo / variable / valor / calidad / marca de tiempo`:

1. La **calidad** hay que *derivarla* en Modbus y MQTT y *traducirla* en OPC UA. Conviene un conjunto mínimo
   propio (por ejemplo bueno / incierto / malo / sin comunicación) y una regla explícita por protocolo.
2. La **marca de tiempo** tiene dos orígenes distintos (fuente vs lectura). Guardar ambas cuando existan.
3. En Modbus, la escala, el signo y el orden de palabras deben ser **configuración por variable** del gateway,
   con pruebas, no código disperso.
4. Para OPC UA, identificar nodos por ruta de navegación o por NodeId estable, no por el número de orden.

---

## 5. Vocabulario (solo se nombra; no se implementa)

Para entender de qué hablan en una conversación del sector. No hay simulador ni experiencia práctica de ninguno.

| Protocolo | Para qué se usa, a grandes rasgos |
|---|---|
| PROFINET | Ethernet industrial para automatización de fábrica (ecosistema Siemens/PI) |
| EtherNet/IP | Ethernet industrial sobre CIP (ecosistema Rockwell/ODVA) |
| Siemens S7 (S7comm) | Acceso a PLC Siemens S7 por TCP, normalmente puerto 102 |
| BACnet | Automatización de edificios: climatización, iluminación |
| DNP3 | Telecontrol en agua y energía (SCADA de compañías de servicios) |
| IEC 60870-5-104 | Telecontrol en redes eléctricas, sobre TCP (puerto 2404) |
| IEC 61850 | Automatización de subestaciones eléctricas |

---

## 6. Estado del criterio de aceptación de la fase 1

> *Hecho cuando:* capturas con Wireshark de una lectura Modbus, una suscripción OPC UA y una publicación MQTT,
> anotadas con lo que se ve.

- Capturas de las tres: **hechas**, versionadas en `docs/capturas/`, anotadas arriba con tramas y bytes.
- Herramienta: **TShark** (el motor de Wireshark) en contenedor. **No** se ha abierto Wireshark con interfaz
  gráfica ni un cliente OPC UA externo gráfico (UaExpert u otro): quedan como paso manual para quien ejecute el
  proyecto, y son el complemento natural para verificar el simulador con una herramienta ajena a las librerías de Python.
