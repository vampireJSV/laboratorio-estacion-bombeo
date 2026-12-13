"""Comprobación de salud: el publicador está conectado (status retenido = "online")
y hay telemetría reciente.
"""

from __future__ import annotations

import json
import sys
import threading

import paho.mqtt.client as mqtt

from mqtt_sim.publisher import HOST, PORT, STATUS_TOPIC, TOPIC_PREFIX

TIMEOUT_S = 6.0


def check() -> int:
    seen: dict[str, str] = {}
    ready = threading.Event()

    def on_connect(c, _u, _f, reason_code, _p):  # noqa: ANN001
        if reason_code.is_failure:
            ready.set()
            return
        c.subscribe([(STATUS_TOPIC, 1), (f"{TOPIC_PREFIX}/level", 1)])

    def on_message(_c, _u, msg):  # noqa: ANN001
        seen[msg.topic] = msg.payload.decode()
        if STATUS_TOPIC in seen and f"{TOPIC_PREFIX}/level" in seen:
            ready.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="healthcheck-mqtt-sensors")
    client.on_connect, client.on_message = on_connect, on_message
    try:
        client.connect(HOST, PORT, keepalive=10)
    except OSError as exc:
        print(f"broker inaccesible: {exc}", file=sys.stderr)
        return 1
    client.loop_start()
    ready.wait(TIMEOUT_S)
    client.loop_stop()
    client.disconnect()

    if seen.get(STATUS_TOPIC) != "online":
        print(f"status no es online: {seen.get(STATUS_TOPIC)!r}", file=sys.stderr)
        return 1
    level_msg = seen.get(f"{TOPIC_PREFIX}/level")
    if level_msg is None:
        print("sin telemetría de level", file=sys.stderr)
        return 1
    print({"status": seen[STATUS_TOPIC], "level": json.loads(level_msg)})
    return 0


if __name__ == "__main__":
    sys.exit(check())
