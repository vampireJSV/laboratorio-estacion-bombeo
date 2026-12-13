"""Fuente OPC UA: suscripción con elementos monitorizados (el servidor avisa de los cambios).

OPC UA sí trae calidad (StatusCode) y hora de la fuente (SourceTimestamp): se traducen al modelo común.
Los nodos se resuelven por RUTA de navegación (Objects/PumpingStation/Level), no por el NodeId numérico,
que en el simulador depende del orden de creación (hallazgo de la fase 1).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from asyncua import Client

from gateway import config
from gateway.backoff import Backoff
from gateway.hub import Hub
from gateway.model import Quality, Sample
from gateway.normalize import coerce_value, quality_from_opcua_status
from gateway.rawinfo import opcua_raw

log = logging.getLogger("gateway.opcua")
DEVICE = config.OPCUA_DEVICE
WATCH_EVERY_S = 2.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(ts: datetime | None) -> datetime | None:
    if ts is None:
        return None
    return ts.astimezone(timezone.utc) if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


class _Handler:
    """Recibe las notificaciones de cambio. ``variables`` mapea NodeId -> variable normalizada."""

    def __init__(self, hub: Hub, variables: dict[str, str]) -> None:
        self._hub, self._variables = hub, variables

    def datachange_notification(self, node, val, data) -> None:  # noqa: ANN001 - firma fijada por asyncua
        variable = self._variables.get(node.nodeid.to_string())
        if variable is None:
            return
        item = data.monitored_item.Value
        quality = quality_from_opcua_status(item.StatusCode.value)
        value = coerce_value(val)
        if value is None:  # tipo inesperado o NaN: el servidor dice "bien" pero no hay número utilizable
            quality = Quality.BAD
        if quality in (Quality.BAD, Quality.NO_COMM):
            value = None
        status = item.StatusCode.value
        raw = opcua_raw(node.nodeid.to_string(), f"{config.OPCUA_OBJECT}/{config.OPCUA_NODES[variable]}", val, status,
                        getattr(item.StatusCode, "name", None), _as_utc(item.SourceTimestamp),
                        _as_utc(item.ServerTimestamp), quality, coerce_value(val) is not None)
        self._hub.emit(Sample(DEVICE, variable, value, quality, _now(), _as_utc(item.SourceTimestamp), raw=raw))

    def status_change_notification(self, status) -> None:  # noqa: ANN001
        log.warning("cambio de estado de la suscripción: %s", status)


async def run(settings: config.Settings, hub: Hub) -> None:
    backoff = Backoff()
    while True:
        # auto_reconnect=False (por defecto): la reconexión la gestionamos aquí, con registro y backoff.
        client = Client(settings.opcua_url, timeout=settings.io_timeout_s)
        try:
            await client.connect()
            idx = await client.get_namespace_index(config.OPCUA_NAMESPACE_URI)
            nodes = {}
            for variable, browse_name in config.OPCUA_NODES.items():
                node = await client.nodes.objects.get_child(
                    [f"{idx}:{config.OPCUA_OBJECT}", f"{idx}:{browse_name}"]
                )
                nodes[node.nodeid.to_string()] = (variable, node)
            handler = _Handler(hub, {nid: var for nid, (var, _) in nodes.items()})
            subscription = await client.create_subscription(settings.opcua_publish_ms, handler)
            await subscription.subscribe_data_change([node for _, node in nodes.values()])
            hub.source_up(DEVICE, _now(), f"{settings.opcua_url} ns={idx}, {len(nodes)} elementos monitorizados")
            backoff.reset()
            while True:
                await asyncio.sleep(WATCH_EVERY_S)
                await client.check_connection()  # lanza excepción si la sesión se ha perdido
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - cualquier fallo de sesión = sin comunicación
            hub.source_down(DEVICE, _now(), f"{type(exc).__name__}: {exc}")
        finally:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=2)
            except Exception:  # noqa: BLE001 - ya estaba caído; no hay nada más que limpiar
                pass
        await asyncio.sleep(backoff.next_delay())
