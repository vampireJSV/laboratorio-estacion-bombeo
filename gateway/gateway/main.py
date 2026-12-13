"""Punto de entrada: arranca las tres fuentes y el almacén bajo supervisión.

Cada tarea está supervisada: si una acaba por una excepción inesperada se registra y se reinicia
con backoff. Que falle una fuente (o la base de datos) no debe tumbar el proceso.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path

from gateway import config
from gateway.alarms import AlarmEngine
from gateway.backoff import Backoff
from gateway.hub import Hub
from gateway.live import LiveState
from gateway.sources import modbus, mqtt, opcua
from gateway.store import Store
from gateway.web import WebServer

log = logging.getLogger("gateway")

HEARTBEAT_S = 5.0
STATS_S = 30.0


async def supervise(name: str, factory: Callable[[], Awaitable[None]]) -> None:
    backoff = Backoff()
    while True:
        started = time.monotonic()
        try:
            await factory()
            log.warning("la tarea %s terminó sin error; se reinicia", name)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("la tarea %s falló; se reinicia", name)
        if time.monotonic() - started > 60:
            backoff.reset()  # estuvo estable un rato: no acumular espera
        await asyncio.sleep(backoff.next_delay())


async def heartbeat(path: str) -> None:
    """Prueba de vida del bucle de eventos: lo que consulta el healthcheck del contenedor."""
    file = Path(path)
    while True:
        file.write_text(str(time.time()))
        await asyncio.sleep(HEARTBEAT_S)


async def alarm_clock(hub: Hub) -> None:
    """Reloj del motor de alarmas: vencen retardos y se detectan silencios aunque no lleguen muestras."""
    while True:
        await asyncio.sleep(1.0)
        hub.tick(datetime.now(timezone.utc))


async def stats(hub: Hub, store: Store) -> None:
    last_written, last_t = 0, time.monotonic()
    while True:
        await asyncio.sleep(STATS_S)
        now = time.monotonic()
        rate = (store.written - last_written) / (now - last_t)
        last_written, last_t = store.written, now
        log.info(
            "estado: bd=%s escritas=%d (%.1f/s) en_buffer=%d descartadas=%d alarmas_activas=%d dispositivos=%s",
            "ok" if store.connected else "CAÍDA", store.written, rate, len(hub.samples), hub.samples.dropped,
            len(hub.engine_active()), dict(hub.state),
        )


async def amain() -> None:
    settings = config.Settings.from_env()
    hub = Hub(config.catalog(), buffer_size=settings.buffer_size)
    engine = AlarmEngine(config.alarm_config(), hub.record)
    hub.attach_engine(engine)
    store = Store(hub, settings, engine)
    live = LiveState()
    hub.attach_live(live)

    tasks = [
        asyncio.create_task(supervise("almacén", store.run), name="store"),
        asyncio.create_task(supervise("modbus", lambda: modbus.run(settings, hub)), name="modbus"),
        asyncio.create_task(supervise("opcua", lambda: opcua.run(settings, hub)), name="opcua"),
        asyncio.create_task(supervise("mqtt", lambda: mqtt.run(settings, hub)), name="mqtt"),
        asyncio.create_task(supervise("web", lambda: WebServer(hub, live, settings, store=store).run()), name="web"),
        asyncio.create_task(alarm_clock(hub), name="alarms"),
        asyncio.create_task(heartbeat(settings.health_file), name="heartbeat"),
        asyncio.create_task(stats(hub, store), name="stats"),
    ]

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log.info("gateway en marcha")
    await stop.wait()

    log.info("cerrando…")
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("asyncua").setLevel(logging.ERROR)
    logging.getLogger("pymodbus").setLevel(logging.ERROR)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(amain())


if __name__ == "__main__":
    main()
