"""Escritura en TimescaleDB: lotes, reconexión con backoff y amortiguación si la base cae.

Garantía: **al menos una vez** y con orden por fuente. Si la base de datos no responde, las muestras
se acumulan en el buffer del Hub (acotado: si se llena, se descarta lo más antiguo y se cuenta) y se
vuelcan al reconectar. Una caída de la base NO tumba a las fuentes ni al proceso.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from importlib import resources

import psycopg

from gateway import config
from gateway.backoff import Backoff
from gateway.hub import Hub
from gateway.model import Sample, SourceEvent

log = logging.getLogger("gateway.store")

INSERT_SAMPLE = (
    "INSERT INTO measurements (ts, device, variable, value, quality, source_ts) "
    "VALUES (%s, %s, %s, %s, %s, %s)"
)
INSERT_EVENT = "INSERT INTO source_events (ts, device, state, detail) VALUES (%s, %s, %s, %s)"
UPSERT_VARIABLE = (
    "INSERT INTO variables (device, variable, unit, description) VALUES (%s, %s, %s, %s) "
    "ON CONFLICT (device, variable) DO UPDATE SET unit = EXCLUDED.unit, description = EXCLUDED.description"
)


def _row(s: Sample) -> tuple:
    return (s.ts, s.device, s.variable, s.value, s.quality.value, s.source_ts)


class Store:
    def __init__(self, hub: Hub, settings: config.Settings) -> None:
        self._hub = hub
        self._s = settings
        self.connected = False
        self.written = 0
        self.last_flush_monotonic = 0.0

    async def run(self) -> None:
        backoff = Backoff(initial=1.0, maximum=15.0)
        while True:
            try:
                conn = await psycopg.AsyncConnection.connect(
                    self._s.db_dsn, autocommit=True, connect_timeout=5, options="-c statement_timeout=10000"
                )
                async with conn:
                    await self._prepare(conn)
                    self.connected = True
                    backoff.reset()
                    log.info("conectado a la base de datos")
                    await self._flush_loop(conn)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - cualquier fallo de BD = reconectar
                if self.connected:
                    log.error("base de datos no disponible: %s (buffer: %d muestras)", exc, len(self._hub.samples))
                else:
                    log.warning("no se pudo conectar a la base de datos: %s", exc)
                self.connected = False
                await asyncio.sleep(backoff.next_delay())

    async def _prepare(self, conn: psycopg.AsyncConnection) -> None:
        schema = resources.files("gateway").joinpath("schema.sql").read_text(encoding="utf-8")
        await conn.execute(schema)
        rows = [
            (device, variable, *config.VARIABLES[variable])
            for device, variables in config.catalog().items()
            for variable in variables
        ]
        async with conn.cursor() as cur:
            await cur.executemany(UPSERT_VARIABLE, rows)

    async def _flush_loop(self, conn: psycopg.AsyncConnection) -> None:
        try:
            while True:
                await asyncio.wait_for(self._flush_all(conn), timeout=20)
                await asyncio.sleep(self._s.flush_interval_s)
        except asyncio.CancelledError:
            # Cierre ordenado: último intento de volcar lo pendiente.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._flush_all(conn), timeout=3)
            raise

    async def _flush_all(self, conn: psycopg.AsyncConnection) -> None:
        while len(self._hub.samples) or self._hub.events:
            await self._flush_events(conn)
            await self._flush_samples(conn)
        self.last_flush_monotonic = time.monotonic()

    async def _flush_samples(self, conn: psycopg.AsyncConnection) -> None:
        batch = self._hub.samples.take(self._s.flush_batch)
        if not batch:
            return
        try:
            async with conn.transaction(), conn.cursor() as cur:
                await cur.executemany(INSERT_SAMPLE, [_row(s) for s in batch])
        except BaseException:
            self._hub.samples.requeue_front(batch)  # no se pierde: vuelve al principio
            raise
        self.written += len(batch)

    async def _flush_events(self, conn: psycopg.AsyncConnection) -> None:
        events: list[SourceEvent] = []
        while self._hub.events:
            events.append(self._hub.events.popleft())
        if not events:
            return
        try:
            async with conn.transaction(), conn.cursor() as cur:
                await cur.executemany(INSERT_EVENT, [(e.ts, e.device, e.state, e.detail) for e in events])
        except BaseException:
            self._hub.events.extendleft(reversed(events))
            raise
