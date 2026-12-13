"""Fuente MQTT: el dispositivo publica; el gateway se suscribe.

paho corre en su propio hilo, así que cada mensaje entra al bucle de asyncio con ``call_soon_threadsafe``.

Estado del dispositivo (dos señales distintas, ambas válidas):
- ``lab/mqtt-sensors/status`` = "offline" (Last Will o cierre limpio) → el sensor está caído.
- Se pierde la conexión con el broker → no sabemos nada de ningún sensor.
En los dos casos el dispositivo pasa a NO_COMM. "online" o telemetría nueva lo recuperan.

Reconexión: la hace paho (``reconnect_delay_set``: espera exponencial 1..15 s) y se vuelve a suscribir
en cada ``on_connect``.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

from gateway import config
from gateway.hub import Hub
from gateway.model import Quality, Sample
from gateway.normalize import parse_mqtt_payload
from gateway.rawinfo import mqtt_raw

log = logging.getLogger("gateway.mqtt")
DEVICE = config.MQTT_DEVICE
STATUS_TOPIC = f"{config.MQTT_TOPIC_PREFIX}/status"


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def run(settings: config.Settings, hub: Hub) -> None:
    loop = asyncio.get_running_loop()

    def on_connect(client, _userdata, _flags, reason_code, _properties):  # noqa: ANN001 - hilo de paho
        if reason_code.is_failure:
            loop.call_soon_threadsafe(hub.source_down, DEVICE, _now(), f"conexión rechazada: {reason_code}")
            return
        client.subscribe([(f"{config.MQTT_TOPIC_PREFIX}/#", 1)])
        log.info("conectado al broker %s:%d", settings.mqtt_host, settings.mqtt_port)

    def on_disconnect(_client, _userdata, _flags, reason_code, _properties):  # noqa: ANN001
        loop.call_soon_threadsafe(hub.source_down, DEVICE, _now(), f"broker desconectado: {reason_code}")

    def handle(topic: str, payload: bytes, retained: bool, qos: int = 0) -> None:  # en el hilo del bucle
        now = _now()
        if topic == STATUS_TOPIC:
            state = payload.decode("utf-8", errors="replace").strip().lower()
            if state == "online":
                hub.source_up(DEVICE, now, "status=online")
            elif state == "offline":
                hub.source_down(DEVICE, now, "status=offline (Last Will o cierre)")
            return
        variable = config.MQTT_TOPICS.get(topic.removeprefix(config.MQTT_TOPIC_PREFIX + "/"))
        if variable is None:
            return
        value, source_ts, quality = parse_mqtt_payload(payload, retained, now)
        if quality is Quality.BAD:
            log.warning("payload ilegible en %s: %r", topic, payload[:80])
        hub.emit(Sample(DEVICE, variable, value, quality, now, source_ts, raw=mqtt_raw(topic, payload, retained, qos, quality)))
        # Telemetría viva (no retenida) y válida ⇒ el sensor está comunicando.
        if not retained and quality is not Quality.BAD:
            hub.source_up(DEVICE, now, "recibiendo telemetría")

    def on_message(_client, _userdata, msg):  # noqa: ANN001
        loop.call_soon_threadsafe(handle, msg.topic, bytes(msg.payload), bool(msg.retain), int(msg.qos))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="gateway-acquisition")
    client.reconnect_delay_set(min_delay=1, max_delay=15)
    client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message
    client.connect_async(settings.mqtt_host, settings.mqtt_port, keepalive=15)  # tolera broker ausente
    client.loop_start()
    try:
        # connect_async fallido no dispara on_disconnect: si pasado un tiempo nunca hubo contacto
        # (ni estado ni telemetría), el dispositivo debe constar como caído y no como "desconocido".
        await asyncio.sleep(10)
        if hub.state.get(DEVICE) is None:
            hub.source_down(DEVICE, _now(), "sin respuesta del broker tras 10 s")
        await asyncio.Event().wait()  # vive hasta que lo cancelen
    finally:
        client.loop_stop()
        client.disconnect()
