"""Fase 1 — recorrido manual de MQTT contra el broker.

Cubre: QoS 0/1/2, mensajes retenidos y Last Will and Testament. Usa topics propios
(``lab/walkthrough/...``) y limpia lo retenido al terminar.

Uso: python mqtt_walkthrough.py --host mosquitto
"""

from __future__ import annotations

import argparse
import threading
import time

import paho.mqtt.client as mqtt

P = "lab/walkthrough"


def titulo(texto: str) -> None:
    print(f"\n=== {texto}")


def cliente(cid: str, recibidos: list | None = None, suscribir: str | None = None, qos_sub: int = 2):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid)
    listo = threading.Event()

    def on_connect(cl, _u, _f, rc, _p):  # noqa: ANN001
        if suscribir:
            cl.subscribe(suscribir, qos=qos_sub)
        else:
            listo.set()

    def on_subscribe(_cl, _u, _mid, _rcs, _p):  # noqa: ANN001
        listo.set()

    def on_message(_cl, _u, m):  # noqa: ANN001
        if recibidos is not None:
            recibidos.append((m.topic, m.payload.decode(), m.qos, m.retain))

    c.on_connect, c.on_subscribe, c.on_message = on_connect, on_subscribe, on_message
    return c, listo


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="mosquitto")
    ap.add_argument("--port", type=int, default=1883)
    args = ap.parse_args()

    titulo("QoS 0, 1 y 2: el suscriptor pide QoS 2; el broker entrega con el menor de los dos")
    got: list = []
    sub, listo = cliente("wt-sub", got, f"{P}/qos/#")
    sub.connect(args.host, args.port); sub.loop_start(); listo.wait(3)
    pub, _ = cliente("wt-pub")
    pub.connect(args.host, args.port); pub.loop_start()
    for qos in (0, 1, 2):
        pub.publish(f"{P}/qos/{qos}", f"mensaje con QoS {qos}", qos=qos).wait_for_publish(2)
    time.sleep(1)
    for topic, payload, qos, retain in got:
        print(f"  {topic:22s} '{payload}'  qos_entregado={qos} retenido={retain}")
    sub.loop_stop(); sub.disconnect()

    titulo("Mensaje retenido: un suscriptor NUEVO lo recibe sin que nadie vuelva a publicar")
    pub.publish(f"{P}/retenido", "último valor conocido", qos=1, retain=True).wait_for_publish(2)
    got2: list = []
    late, listo = cliente("wt-late", got2, f"{P}/retenido")
    late.connect(args.host, args.port); late.loop_start(); listo.wait(3); time.sleep(0.5)
    for topic, payload, qos, retain in got2:
        print(f"  {topic}  '{payload}'  retenido={retain}  (la bandera retain=True indica que viene del broker)")
    late.loop_stop(); late.disconnect()

    titulo("Last Will: el cliente cae sin DISCONNECT y el broker publica el testamento")
    got3: list = []
    watcher, listo = cliente("wt-watch", got3, f"{P}/estado")
    watcher.connect(args.host, args.port); watcher.loop_start(); listo.wait(3)
    mortal = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="wt-mortal")
    mortal.will_set(f"{P}/estado", "offline (LWT)", qos=1, retain=False)
    mortal.connect(args.host, args.port, keepalive=5); mortal.loop_start(); time.sleep(0.5)
    mortal.publish(f"{P}/estado", "online", qos=1).wait_for_publish(2)
    mortal._sock.close()  # corte sin DISCONNECT: simula un fallo de red o de proceso
    mortal.loop_stop()
    time.sleep(1.5)
    for topic, payload, qos, retain in got3:
        print(f"  {topic}  '{payload}'")
    watcher.loop_stop(); watcher.disconnect()

    titulo("Telemetría real del simulador (primeros 5 mensajes)")
    got4: list = []
    real, listo = cliente("wt-real", got4, "lab/mqtt-sensors/#", qos_sub=1)
    real.connect(args.host, args.port); real.loop_start(); listo.wait(3)
    t0 = time.time()
    while len(got4) < 5 and time.time() - t0 < 6:
        time.sleep(0.2)
    for topic, payload, qos, retain in got4[:5]:
        print(f"  {topic:32s} {payload}  retenido={retain}")
    real.loop_stop(); real.disconnect()

    titulo("Limpieza: borrar el retenido con un payload vacío retenido")
    pub.publish(f"{P}/retenido", b"", qos=1, retain=True).wait_for_publish(2)
    pub.loop_stop(); pub.disconnect()


if __name__ == "__main__":
    main()
