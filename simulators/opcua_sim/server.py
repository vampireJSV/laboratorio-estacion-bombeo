"""Simulador de una estación con servidor OPC UA (dispositivo ``opcua-station``).

Espacio de direcciones propio (namespace ``urn:lab:pumping-station``)::

    Objects
    └── PumpingStation
        ├── Level            Double   %        (solo lectura)
        ├── Pressure         Double   bar      (solo lectura)
        ├── Temperature      Double   °C       (solo lectura)
        ├── FlowIn           Double   m3/h     (solo lectura)
        ├── PumpRunning      Boolean           (solo lectura)
        ├── Setpoint         Double   %        (escribible; se satura a límites)
        ├── AutoMode         Boolean           (escribible)
        └── PumpCommand      Boolean           (escribible; solo actúa en modo manual)

Seguridad: ``NoSecurity``. Es un laboratorio local; los modos firmado/cifrado con
certificados quedan como ampliación (ver README).
"""

from __future__ import annotations

import asyncio
import logging
import os

from asyncua import Server, ua

from common.plant import Plant, clamp_setpoint

log = logging.getLogger("opcua-station")

HOST = os.getenv("OPCUA_HOST", "0.0.0.0")
PORT = int(os.getenv("OPCUA_PORT", "4840"))
NAMESPACE_URI = "urn:lab:pumping-station"
TICK_S = float(os.getenv("SIM_TICK_SECONDS", "0.5"))
TIME_SCALE = float(os.getenv("SIM_TIME_SCALE", "60"))
SEED = int(os.getenv("OPCUA_SEED", "2"))


async def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)

    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://{HOST}:{PORT}/lab/pumping-station")
    server.set_server_name("Lab pumping station (simulator)")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    idx = await server.register_namespace(NAMESPACE_URI)

    plant = Plant(seed=SEED)
    station = await server.nodes.objects.add_object(idx, "PumpingStation")

    async def add(name: str, value, vtype: ua.VariantType, writable: bool = False):
        node = await station.add_variable(idx, name, ua.Variant(value, vtype))
        if writable:
            await node.set_writable()
        return node

    D, B = ua.VariantType.Double, ua.VariantType.Boolean
    level = await add("Level", 0.0, D)
    pressure = await add("Pressure", 0.0, D)
    temperature = await add("Temperature", 0.0, D)
    flow_in = await add("FlowIn", 0.0, D)
    pump_running = await add("PumpRunning", False, B)
    setpoint = await add("Setpoint", plant.setpoint, D, writable=True)
    auto_mode = await add("AutoMode", True, B, writable=True)
    pump_command = await add("PumpCommand", False, B, writable=True)

    log.info("OPC UA en opc.tcp://%s:%d/lab/pumping-station (ns=%d, %s)", HOST, PORT, idx, NAMESPACE_URI)
    async with server:
        while True:
            # Órdenes escritas por clientes (la consigna se satura y se reescribe).
            plant.auto_mode = bool(await auto_mode.read_value())
            plant.manual_pump_cmd = bool(await pump_command.read_value())
            requested = float(await setpoint.read_value())
            applied = clamp_setpoint(requested)
            plant.set_setpoint(applied)
            if applied != requested:
                await setpoint.write_value(ua.Variant(applied, D))

            snap = plant.step(TICK_S * TIME_SCALE)

            await level.write_value(ua.Variant(snap.level, D))
            await pressure.write_value(ua.Variant(snap.pressure, D))
            await temperature.write_value(ua.Variant(snap.temperature, D))
            await flow_in.write_value(ua.Variant(snap.flow_in, D))
            await pump_running.write_value(ua.Variant(snap.pump_running, B))
            await asyncio.sleep(TICK_S)


if __name__ == "__main__":
    asyncio.run(main())
