"""Sensores simulados que publican por MQTT (dispositivo ``mqtt-sensors``).

Topics (prefijo ``lab/mqtt-sensors``)::

    status        "online" / "offline"   retenido, QoS 1; "offline" lo publica el broker (LWT)
    level         {"value": 51.2, "unit": "%",    "ts": "2026-12-13T16:30:00.123+00:00"}
    pressure      {"value": 0.8,  "unit": "bar",  "ts": ...}
    temperature   {"value": 18.1, "unit": "degC", "ts": ...}
    flow_in       {"value": 40.7, "unit": "m3/h", "ts": ...}
    pump_running  {"value": true, "ts": ...}     retenido (es un estado, no una medida)

La telemetría va con QoS 1 y sin retener; el estado de la bomba, retenido.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

from common.plant import Plant

log = logging.getLogger("mqtt-sensors")

HOST = os.getenv("MQTT_HOST", "mosquitto")
PORT = int(os.getenv("MQTT_PORT", "1883"))
DEVICE = "mqtt-sensors"
TOPIC_PREFIX = f"lab/{DEVICE}"
STATUS_TOPIC = f"{TOPIC_PREFIX}/status"
TICK_S = float(os.getenv("SIM_TICK_SECONDS", "0.5"))
TIME_SCALE = float(os.getenv("SIM_TIME_SCALE", "60"))
PUBLISH_EVERY_S = float(os.getenv("MQTT_PUBLISH_SECONDS", "2"))
SEED = int(os.getenv("MQTT_SEED", "3"))


def payload(value: float | bool, unit: str | None = None) -> str:
    body: dict[str, object] = {"value": value}
    if unit:
        body["unit"] = unit
    body["ts"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return json.dumps(body)


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{DEVICE}-simulator")
    client.will_set(STATUS_TOPIC, "offline", qos=1, retain=True)  # Last Will and Testament
    client.reconnect_delay_set(min_delay=1, max_delay=15)

    def on_connect(c, _userdata, _flags, reason_code, _properties):  # noqa: ANN001
        if reason_code.is_failure:
            log.error("conexión rechazada: %s", reason_code)
            return
        log.info("conectado a %s:%d", HOST, PORT)
        c.publish(STATUS_TOPIC, "online", qos=1, retain=True)

    def on_disconnect(_c, _userdata, _flags, reason_code, _properties):  # noqa: ANN001
        log.warning("desconectado (%s); paho reintenta solo", reason_code)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.connect_async(HOST, PORT, keepalive=15)  # tolera broker aún no disponible
    client.loop_start()

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    plant = Plant(seed=SEED)
    since_publish = PUBLISH_EVERY_S  # publica en el primer ciclo
    while not stop.wait(TICK_S):
        snap = plant.step(TICK_S * TIME_SCALE)
        since_publish += TICK_S
        if since_publish < PUBLISH_EVERY_S or not client.is_connected():
            continue
        since_publish = 0.0
        client.publish(f"{TOPIC_PREFIX}/level", payload(round(snap.level, 2), "%"), qos=1)
        client.publish(f"{TOPIC_PREFIX}/pressure", payload(round(snap.pressure, 3), "bar"), qos=1)
        client.publish(f"{TOPIC_PREFIX}/temperature", payload(round(snap.temperature, 2), "degC"), qos=1)
        client.publish(f"{TOPIC_PREFIX}/flow_in", payload(round(snap.flow_in, 2), "m3/h"), qos=1)
        client.publish(f"{TOPIC_PREFIX}/pump_running", payload(snap.pump_running), qos=1, retain=True)

    # Cierre limpio: publicamos "offline" nosotros (con DISCONNECT limpio el broker no envía el LWT).
    info = client.publish(STATUS_TOPIC, "offline", qos=1, retain=True)
    info.wait_for_publish(timeout=2)
    client.disconnect()
    client.loop_stop()


if __name__ == "__main__":
    main()
