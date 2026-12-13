"""Fase 1 — recorrido manual de OPC UA contra el simulador.

Cubre: endpoints y modos de seguridad, navegación del espacio de direcciones, atributos de un nodo,
suscripción con elementos monitorizados y escritura.

Uso: python opcua_walkthrough.py --url opc.tcp://opcua-station:4840/lab/pumping-station
"""

from __future__ import annotations

import argparse
import asyncio

from asyncua import Client, ua


def titulo(texto: str) -> None:
    print(f"\n=== {texto}")


class Manejador:
    def __init__(self) -> None:
        self.eventos: list[tuple[str, float, str, str]] = []

    def datachange_notification(self, node, val, data):  # noqa: ANN001
        mi = data.monitored_item.Value
        self.eventos.append((node.nodeid.to_string(), val, mi.StatusCode.name, str(mi.SourceTimestamp)))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="opc.tcp://opcua-station:4840/lab/pumping-station")
    args = ap.parse_args()

    titulo("GetEndpoints: modos de seguridad que ofrece el servidor")
    probe = Client(args.url)
    for ep in await probe.connect_and_get_server_endpoints():
        print(f"  {ep.EndpointUrl}  modo={ep.SecurityMode.name}  política={ep.SecurityPolicyUri.rsplit('#', 1)[-1]}")
    await probe.disconnect()

    async with Client(args.url) as c:
        idx = await c.get_namespace_index("urn:lab:pumping-station")
        titulo("Espacios de nombres")
        for i, uri in enumerate(await c.get_namespace_array()):
            print(f"  ns={i}: {uri}")

        titulo("Navegación: Objects → PumpingStation")
        estacion = await c.nodes.objects.get_child([f"{idx}:PumpingStation"])
        for n in await estacion.get_children():
            print(f"  {n.nodeid.to_string():22s} {(await n.read_browse_name()).Name}")

        titulo("Atributos del nodo Level")
        nivel = await estacion.get_child([f"{idx}:Level"])
        dv = await nivel.read_data_value()
        print(f"  NodeId       = {nivel.nodeid.to_string()}")
        print(f"  NodeClass    = {(await nivel.read_node_class()).name}")
        print(f"  Value        = {dv.Value.Value!r} ({dv.Value.VariantType.name})")
        print(f"  StatusCode   = {dv.StatusCode.name}")
        print(f"  SourceTime   = {dv.SourceTimestamp}")
        print(f"  ServerTime   = {dv.ServerTimestamp}")
        print(f"  AccessLevel  = {sorted(a.name for a in await nivel.get_user_access_level())}")

        titulo("Suscripción: intervalo 500 ms, 3 elementos monitorizados, 3 s de escucha")
        h = Manejador()
        sub = await c.create_subscription(500, h)
        for nombre in ("Level", "Pressure", "PumpRunning"):
            await sub.subscribe_data_change(await estacion.get_child([f"{idx}:{nombre}"]))
        await asyncio.sleep(3)
        for nodeid, val, status, src in h.eventos[:6]:
            print(f"  {nodeid:22s} valor={val!r:22} {status}  {src}")
        print(f"  ... {len(h.eventos)} notificaciones en total (la primera de cada nodo es el valor inicial)")
        await sub.delete()

        titulo("Escritura: Setpoint = 82.5; luego restaurar a 70.0")
        sp = await estacion.get_child([f"{idx}:Setpoint"])
        await sp.write_value(ua.Variant(82.5, ua.VariantType.Double))
        print(f"  leído de vuelta: {await sp.read_value()}")
        await sp.write_value(ua.Variant(70.0, ua.VariantType.Double))


if __name__ == "__main__":
    asyncio.run(main())
