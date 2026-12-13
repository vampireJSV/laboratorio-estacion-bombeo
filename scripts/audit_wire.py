#!/usr/bin/env python3
"""Contrasta lo que el gateway dice haber recibido (tabla raw_log) con lo que viajó POR EL CABLE (TShark).

Método
  1. Se captura durante N segundos el tráfico real: Modbus en el contenedor del PLC (puerto 502) y MQTT en el del
     broker (puerto 1883). TShark corre en un contenedor que comparte el espacio de red (como en la fase 1).
  2. Se extraen de la captura los registros de las respuestas Modbus FC04 y los payloads MQTT PUBLISH que el
     broker envía al gateway, con la hora de cada paquete.
  3. Se leen de ``raw_log`` las filas del mismo intervalo y se comparan una a una: los registros, que son enteros
     de 16 bits, tienen que ser IDÉNTICOS; los payloads MQTT también (texto exacto).

Qué demuestra: que el "raw" del gateway no es una reconstrucción sino lo que llegó, y que la decodificación parte de
los mismos números que vio la red. Qué NO demuestra: nada sobre OPC UA (su cuerpo es binario y no se disecciona aquí).
Mide además el retardo entre que el paquete pasa por la tarjeta de red y el gateway registra la muestra.

Uso:  python3 scripts/audit_wire.py [segundos=8] [--selftest]
      --selftest  falsea un valor en memoria y comprueba que la comparación lo detecta (control negativo)
"""

from __future__ import annotations

import statistics
import subprocess
import sys
import threading
import time

IMG = "nicolaka/netshoot:latest"
# Orden de los registros de la lectura FC04 inicio=0 cantidad=5 (ver gateway/config.py)
MODBUS_LAYOUT = {"level": (0, 1), "pressure": (1, 2), "temperature": (2, 3), "flow_in": (3, 5)}
TOLERANCE_BEFORE_S = 0.05   # el gateway puede registrar ligeramente antes de lo que marca la hora del paquete (relojes/redondeo)
TOLERANCE_AFTER_S = 1.0


def sh(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 120), **kw)


def container_id(service: str) -> str:
    cid = sh(["docker", "compose", "ps", "-q", service]).stdout.strip()
    if not cid:
        sys.exit(f"el servicio {service} no está en marcha (docker compose up -d)")
    return cid


def capture(service: str, port: int, seconds: int, out: dict, key: str) -> None:
    cid = container_id(service)
    p = subprocess.run(
        ["docker", "run", "--rm", "--cap-add", "NET_RAW", "--cap-add", "NET_ADMIN", "--net", f"container:{cid}", IMG,
         "tshark", "-q", "-i", "eth0", "-f", f"tcp port {port}", "-a", f"duration:{seconds}", "-w", "-"],
        capture_output=True, timeout=seconds + 60)
    out[key] = p.stdout if p.returncode == 0 else b""
    if p.returncode != 0:
        print(f"  tshark ({key}) falló: {p.stderr.decode(errors='replace')[-200:]}", file=sys.stderr)


def dissect(pcap: bytes, display_filter: str, fields: list[str]) -> list[list[str]]:
    cmd = ["docker", "run", "--rm", "-i", IMG, "tshark", "-r", "-", "-Y", display_filter, "-T", "fields"]
    for f in fields:
        cmd += ["-e", f]
    p = subprocess.run(cmd, input=pcap, capture_output=True, timeout=120)
    return [line.split("\t") for line in p.stdout.decode(errors="replace").splitlines() if line.strip()]


def psql(query: str) -> list[list[str]]:
    p = sh(["docker", "compose", "exec", "-T", "timescaledb", "psql", "-U", "lab", "-d", "lab", "-At", "-F", "\x1f", "-c", query])
    if p.returncode != 0:
        sys.exit("consulta a la base de datos fallida: " + p.stderr[-200:])
    return [line.split("\x1f") for line in p.stdout.splitlines() if line.strip()]


def first_at_or_after(rows: list[tuple[float, str]], t: float) -> tuple[float, str] | None:
    for ts, val in rows:  # rows ordenadas por ts
        if ts >= t - TOLERANCE_BEFORE_S:
            return ts, val if ts <= t + TOLERANCE_AFTER_S else None
    return None


def check_modbus(pcap: bytes, t0: float, t1: float, selftest: bool = False) -> bool:
    print("\n== Modbus TCP: registros del cable vs raw_log ==")
    packets = dissect(pcap, "mbtcp && modbus.func_code == 4 && tcp.srcport == 502 && modbus.byte_cnt == 10",
                      ["frame.time_epoch", "modbus.regval_uint16"])
    if not packets:
        print("  no se capturó ninguna respuesta FC04 de 5 registros")
        return False
    db: dict[str, list[tuple[float, str]]] = {v: [] for v in MODBUS_LAYOUT}
    for epoch, variable, raw in psql(
            "SELECT extract(epoch from ts), variable, raw->'raw' FROM raw_log WHERE device='modbus-plc' "
            f"AND variable IN ('level','pressure','temperature','flow_in') AND ts BETWEEN to_timestamp({t0 - 2}) AND to_timestamp({t1 + 3}) "
            "ORDER BY ts"):
        db[variable].append((float(epoch), raw.replace(" ", "")))
    ok = bad = missing = 0
    offsets: list[float] = []
    for epoch, regs in packets:
        t = float(epoch)
        values = [int(x) for x in regs.split(",")]
        for variable, (a, b) in MODBUS_LAYOUT.items():
            expected = "[" + ",".join(str(v) for v in values[a:b]) + "]"
            hit = first_at_or_after(db[variable], t)
            if hit is None or hit[1] is None:
                missing += 1
                continue
            offsets.append(hit[0] - t)
            if selftest and ok + bad == 0:
                expected = "[0]"  # autoprueba: se falsea UN valor esperado y la comparación debe detectarlo
            if hit[1] == expected:
                ok += 1
            else:
                bad += 1
                print(f"  ✗ t={t:.3f} {variable}: cable={expected} raw_log={hit[1]}")
    print(f"  respuestas capturadas: {len(packets)}  ·  comparaciones: {ok + bad + missing}")
    print(f"  idénticas: {ok}  ·  distintas: {bad}  ·  sin fila en raw_log: {missing}")
    if offsets:
        print(f"  retardo paquete → muestra registrada: mediana {statistics.median(offsets) * 1000:.1f} ms · máx {max(offsets) * 1000:.1f} ms")
    if selftest:
        print("  autoprueba:", "OK, la diferencia provocada se detectó" if bad == 1 else f"FALLO: se esperaba 1 diferencia y hubo {bad}")
        return bad == 1
    return bad == 0 and ok > 0 and missing <= max(2, (ok + bad) // 20)


def check_mqtt(pcap: bytes, t0: float, t1: float) -> bool:
    print("\n== MQTT: payloads del cable vs raw_log ==")
    packets = dissect(pcap, "mqtt.msgtype == 3 && tcp.srcport == 1883", ["frame.time_epoch", "mqtt.topic", "mqtt.msg"])
    flat = []  # un segmento TCP puede llevar varias publicaciones: TShark las devuelve separadas por comas
    for p in packets:
        if len(p) != 3:
            continue
        topics, msgs = p[1].split(","), p[2].split(",")
        if len(topics) != len(msgs):
            continue
        flat += [[p[0], tp, m] for tp, m in zip(topics, msgs) if m and tp.startswith("lab/mqtt-sensors/") and not tp.endswith("/status")]
    packets = flat
    if not packets:
        print("  no se capturó ninguna publicación (el simulador publica cada 2 s)")
        return False
    db: dict[str, list[tuple[float, str]]] = {}
    for epoch, topic, payload in psql(
            "SELECT extract(epoch from ts), raw->>'topic', raw->>'payload' FROM raw_log WHERE device='mqtt-sensors' "
            f"AND raw->>'p'='mqtt' AND ts BETWEEN to_timestamp({t0 - 2}) AND to_timestamp({t1 + 3}) ORDER BY ts"):
        db.setdefault(topic, []).append((float(epoch), payload))
    ok = bad = missing = 0
    for epoch, topic, hexmsg in packets:
        t = float(epoch)
        wire = bytes.fromhex(hexmsg.replace(":", "")).decode("utf-8", errors="replace")
        hit = first_at_or_after(db.get(topic, []), t)
        if hit is None or hit[1] is None:
            missing += 1
        elif hit[1] == wire:
            ok += 1
        else:
            bad += 1
            print(f"  ✗ t={t:.3f} {topic}: cable={wire!r} raw_log={hit[1]!r}")
    print(f"  publicaciones capturadas: {len(packets)}  ·  idénticas: {ok}  ·  distintas: {bad}  ·  sin fila en raw_log: {missing}")
    return bad == 0 and ok > 0 and missing <= max(1, (ok + bad) // 10)


def main() -> int:
    selftest = "--selftest" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    seconds = int(args[0]) if args else 8
    print(f"Capturando {seconds} s de tráfico real (Modbus en :502 y MQTT en :1883)…")
    pcaps: dict[str, bytes] = {}
    t0 = time.time()
    threads = [threading.Thread(target=capture, args=("modbus-plc", 502, seconds, pcaps, "modbus")),
               threading.Thread(target=capture, args=("mosquitto", 1883, seconds, pcaps, "mqtt"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    t1 = time.time()
    time.sleep(3)  # el almacén vuelca por lotes cada ~1 s: se espera a que lo capturado esté en la base de datos
    if selftest:
        return 0 if check_modbus(pcaps.get("modbus", b""), t0, t1, selftest=True) else 1
    results = [check_modbus(pcaps.get("modbus", b""), t0, t1), check_mqtt(pcaps.get("mqtt", b""), t0, t1)]
    print("\nNo comprobado: OPC UA (cuerpo binario; se verificó en la fase 1 con la captura anotada).")
    print("\nRESULTADO:", "el raw del gateway coincide con el cable" if all(results) else "HAY DIFERENCIAS o faltan datos (ver arriba)")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
