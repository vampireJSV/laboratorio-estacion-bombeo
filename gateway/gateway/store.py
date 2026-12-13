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
from datetime import datetime, timezone
from importlib import resources

import psycopg
from psycopg.types.json import Jsonb

from gateway import config
from gateway.backoff import Backoff
from gateway.hub import Hub
from gateway.model import AlarmTransition, ProcessEvent, Sample, SourceEvent

log = logging.getLogger("gateway.store")

INSERT_SAMPLE = (
    "INSERT INTO measurements (ts, device, variable, value, quality, source_ts) "
    "VALUES (%s, %s, %s, %s, %s, %s)"
)
INSERT_RAW = "INSERT INTO raw_log (ts, device, variable, raw) VALUES (%s, %s, %s, %s)"
INSERT_EVENT = "INSERT INTO source_events (ts, device, state, detail) VALUES (%s, %s, %s, %s)"
# Abrir es idempotente: el índice único parcial impide dos alarmas activas iguales (reenvío tras un fallo).
RAISE_ALARM = (
    "INSERT INTO alarms (device, variable, rule, severity, state, opened_ts, opened_value, detail) "
    "VALUES (%s, %s, %s, %s, 'active', %s, %s, %s) "
    "ON CONFLICT (device, variable, rule) WHERE state = 'active' DO NOTHING"
)
# Cerrar también: si ya está cerrada no actualiza ninguna fila.
CLEAR_ALARM = (
    "UPDATE alarms SET state = 'cleared', cleared_ts = %s, cleared_value = %s, "
    "detail = CASE WHEN %s = '' THEN detail ELSE detail || ' | ' || %s END "
    "WHERE device = %s AND variable = %s AND rule = %s AND state = 'active'"
)
INSERT_PROCESS_EVENT = (
    "INSERT INTO process_events (ts, device, variable, old_value, new_value, detail) VALUES (%s, %s, %s, %s, %s, %s)"
)
ACTIVE_ALARMS = "SELECT device, variable, rule FROM alarms WHERE state = 'active'"
UPSERT_VARIABLE = (
    "INSERT INTO variables (device, variable, unit, description) VALUES (%s, %s, %s, %s) "
    "ON CONFLICT (device, variable) DO UPDATE SET unit = EXCLUDED.unit, description = EXCLUDED.description"
)


def _row(s: Sample) -> tuple:
    return (s.ts, s.device, s.variable, s.value, s.quality.value, s.source_ts)


class Store:
    def __init__(self, hub: Hub, settings: config.Settings, engine=None) -> None:  # noqa: ANN001
        self._hub = hub
        self._s = settings
        self._engine = engine
        self._restored = False  # las alarmas activas se restauran UNA vez; luego manda la memoria del motor
        self.connected = False
        self.written = 0
        self.raw_written = 0
        self.raw_dropped = 0  # filas de raw_log descartadas por no poder guardarse (no afecta a las mediciones)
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
        if self._engine is not None and not self._restored:
            async with conn.cursor() as cur:
                await cur.execute(ACTIVE_ALARMS)
                active = [tuple(row) for row in await cur.fetchall()]
            self._engine.restore(active, now=datetime.now(timezone.utc))
            self._restored = True
            if active:
                log.info("restauradas %d alarmas activas desde la base de datos", len(active))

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
        while len(self._hub.samples) or self._hub.events or self._hub.transitions or self._hub.process_events:
            await self._flush_events(conn)
            await self._flush_alarms(conn)
            await self._flush_process_events(conn)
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
        await self._flush_raw(conn, batch)

    async def _flush_raw(self, conn: psycopg.AsyncConnection, batch: list[Sample]) -> None:
        """La evidencia va aparte y NO se reintenta: un dato que Postgres rechaza (p. ej. un jsonb inválido) fallaría
        siempre y, reencolado, bloquearía las mediciones. Se cuenta y se avisa. Si es la conexión la que cae,
        las mediciones ya guardadas se quedan sin evidencia: se acepta (la auditoría es de mejor esfuerzo)."""
        rows = [(s.ts, s.device, s.variable, Jsonb(s.raw)) for s in batch if s.raw is not None]
        if not rows:
            return
        try:
            async with conn.transaction(), conn.cursor() as cur:
                await cur.executemany(INSERT_RAW, rows)
        except psycopg.Error as exc:
            if conn.closed or conn.broken:
                raise  # la conexión está rota: que la gestione el bucle de reconexión
            self.raw_dropped += len(rows)
            log.warning("no se pudo guardar evidencia raw (%d filas descartadas): %s", len(rows), exc)
        else:
            self.raw_written += len(rows)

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

    async def _flush_alarms(self, conn: psycopg.AsyncConnection) -> None:
        items: list[AlarmTransition] = []
        while self._hub.transitions:
            items.append(self._hub.transitions.popleft())
        if not items:
            return
        try:
            async with conn.transaction(), conn.cursor() as cur:
                for t in items:  # en orden: una apertura seguida de su cierre debe aplicarse así
                    if t.kind == "raise":
                        await cur.execute(RAISE_ALARM, (t.device, t.variable, t.rule, t.severity, t.ts, t.value, t.detail))
                    else:
                        await cur.execute(
                            CLEAR_ALARM, (t.ts, t.value, t.detail, t.detail, t.device, t.variable, t.rule)
                        )
        except BaseException:
            self._hub.transitions.extendleft(reversed(items))
            raise

    async def _flush_process_events(self, conn: psycopg.AsyncConnection) -> None:
        items: list[ProcessEvent] = []
        while self._hub.process_events:
            items.append(self._hub.process_events.popleft())
        if not items:
            return
        try:
            async with conn.transaction(), conn.cursor() as cur:
                await cur.executemany(
                    INSERT_PROCESS_EVENT, [(e.ts, e.device, e.variable, e.old_value, e.new_value, e.detail) for e in items]
                )
        except BaseException:
            self._hub.process_events.extendleft(reversed(items))
            raise
