"""Comprobación de salud: se conecta como cliente OPC UA y lee el nivel."""

from __future__ import annotations

import asyncio
import os
import sys

from asyncua import Client

from opcua_sim.server import NAMESPACE_URI


async def check() -> int:
    port = int(os.getenv("OPCUA_PORT", "4840"))
    client = Client(f"opc.tcp://127.0.0.1:{port}/lab/pumping-station", timeout=3)
    try:
        async with client:
            idx = await client.get_namespace_index(NAMESPACE_URI)
            level = await client.nodes.objects.get_child([f"{idx}:PumpingStation", f"{idx}:Level"])
            value = await level.read_value()
            if not 0.0 <= value <= 100.0:
                print(f"nivel fuera de rango: {value}", file=sys.stderr)
                return 1
            print({"level": value, "namespace_index": idx})
            return 0
    except Exception as exc:  # noqa: BLE001 - cualquier fallo = no saludable
        print(f"fallo OPC UA: {exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(check()))
