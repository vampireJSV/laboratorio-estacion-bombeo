"""Fase 1 — recorrido manual de Modbus TCP contra el simulador.

Cada paso imprime qué se pide (función, dirección, cantidad) y qué se recibe, para poder
cruzarlo luego con la captura de red. Al final restaura el estado inicial del simulador.

Uso (dentro de un contenedor de la red de Compose):
    python modbus_walkthrough.py --host modbus-plc --port 502
"""

from __future__ import annotations

import argparse
import time

from pymodbus.client import ModbusTcpClient

from modbus_sim import registers as r

UNIT = 1


def titulo(texto: str) -> None:
    print(f"\n=== {texto}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="modbus-plc")
    ap.add_argument("--port", type=int, default=502)
    args = ap.parse_args()

    c = ModbusTcpClient(args.host, port=args.port, timeout=3)
    assert c.connect(), "no se pudo conectar"

    titulo("FC 03 Read Holding Registers: dir 0, cantidad 1 (consigna)")
    rr = c.read_holding_registers(r.HR_SETPOINT, count=1, device_id=UNIT)
    print(f"registros={rr.registers} -> consigna = {r.decode_u16(rr.registers[0], r.SCALE_SETPOINT)} %")

    titulo("FC 04 Read Input Registers: dir 0, cantidad 5 (nivel, presión, temperatura, caudal)")
    rr = c.read_input_registers(r.IR_LEVEL, count=r.IR_COUNT, device_id=UNIT)
    regs = list(rr.registers)
    print(f"registros={regs} (hex: {[f'0x{x:04X}' for x in regs]})")
    print(f"decodificado={r.decode_input_registers(regs)}")

    titulo("Orden de palabras del float32 (registros 3-4): leerlo mal da basura")
    for orden in ("big", "little"):
        print(f"  orden {orden:6s}: {r.decode_float32(regs[3:5], orden)!r}")

    titulo("FC 01 Read Coils: dir 0, cantidad 2 (auto_mode, pump_command)")
    rr = c.read_coils(0, count=2, device_id=UNIT)
    print(f"bits={rr.bits[:2]}")

    titulo("FC 02 Read Discrete Inputs: dir 0, cantidad 1 (pump_running)")
    rr = c.read_discrete_inputs(0, count=1, device_id=UNIT)
    print(f"bits={rr.bits[:1]}")

    titulo("FC 06 Write Single Register: consigna = 80.0 % (registro 800)")
    wr = c.write_register(r.HR_SETPOINT, 800, device_id=UNIT)
    print(f"eco={wr}")

    titulo("FC 16 Write Multiple Registers: consigna = 75.0 % (1 registro)")
    wr = c.write_registers(r.HR_SETPOINT, [750], device_id=UNIT)
    print(f"eco={wr}")

    titulo("FC 05 Write Single Coil: auto_mode = False; luego pump_command = True")
    print(f"eco={c.write_coil(r.COIL_AUTO_MODE, False, device_id=UNIT)}")
    print(f"eco={c.write_coil(r.COIL_MANUAL_PUMP_CMD, True, device_id=UNIT)}")
    time.sleep(2)  # la planta avanza cada 0,5 s
    di = c.read_discrete_inputs(0, count=1, device_id=UNIT)
    print(f"pump_running tras la orden manual: {di.bits[0]}")

    titulo("FC 15 Write Multiple Coils: auto_mode=True, pump_command=False (vuelta a automático)")
    print(f"eco={c.write_coils(0, [True, False], device_id=UNIT)}")

    titulo("Excepciones: unit id desconocido y dirección fuera de mapa")
    print(f"unit id 7        -> {c.read_input_registers(0, count=1, device_id=7)}")
    print(f"dir 10 (fuera)   -> {c.read_input_registers(10, count=1, device_id=UNIT)}")

    titulo("Restaurar consigna a 70.0 %")
    c.write_register(r.HR_SETPOINT, 700, device_id=UNIT)
    c.close()


if __name__ == "__main__":
    main()
