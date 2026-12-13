"""Comprobación de salud: lee los input registers con un cliente Modbus real.

Sale con código 0 si el simulador responde con valores plausibles.
"""

from __future__ import annotations

import asyncio
import os
import sys

from pymodbus.client import AsyncModbusTcpClient

from modbus_sim import registers as r


async def check() -> int:
    port = int(os.getenv("MODBUS_PORT", "502"))
    unit = int(os.getenv("MODBUS_UNIT_ID", "1"))
    client = AsyncModbusTcpClient("127.0.0.1", port=port, timeout=3)
    try:
        await client.connect()
        if not client.connected:
            print("sin conexión", file=sys.stderr)
            return 1
        rr = await client.read_input_registers(r.IR_LEVEL, count=r.IR_COUNT, device_id=unit)
        if rr.isError():
            print(f"error Modbus: {rr}", file=sys.stderr)
            return 1
        values = r.decode_input_registers(list(rr.registers))
        if not (0.0 <= values["level"] <= 100.0 and 0.0 <= values["pressure"] < 20.0):
            print(f"valores fuera de rango: {values}", file=sys.stderr)
            return 1
        print(values)
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(check()))
