"""Interfaz web: servidor HTTP mínimo (solo lectura) con la biblioteca estándar.

Rutas:
  /                  página (HTML + CSS + JS estáticos, sin recursos externos)
  /api/meta          catálogo de variables, dispositivos y umbrales de alarma (de config.py)
  /api/state         foto del estado actual (memoria del gateway: funciona aunque la BD esté caída)
  /api/stream        Server-Sent Events: foto inicial y después cada muestra/alarma/evento
  /api/history       serie temporal agregada desde TimescaleDB
  /api/log           últimas alarmas, eventos de proceso y cambios de comunicación (BD)
  /api/stats         contadores del flujo: recibidas por fuente, buffer, escrituras en la BD (auditoría)
  /api/trace         últimas filas guardadas de una variable con su evidencia raw (BD)
  /audit.html        auditoría del flujo: diagrama con contadores, seguir un dato, feed en crudo

Decisiones: solo GET; el gateway NO escribe nada en los dispositivos desde la web; se publica solo
en 127.0.0.1 (ver docker-compose.yml) porque no tiene autenticación.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timezone
from importlib import resources
from urllib.parse import parse_qs, urlsplit

from gateway import config
from gateway.hub import Hub
from gateway.live import LiveState, frame

log = logging.getLogger("gateway.web")

KEEPALIVE_S = 10.0
MAX_HEADER_LINES = 64
DB_CONCURRENCY = 4
HISTORY_POINTS = 300  # puntos máximos por serie: el tamaño del "cubo" se ajusta al intervalo pedido

STATIC = {  # lista blanca: nada de rutas de fichero construidas desde la petición
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/audit.html": ("audit.html", "text/html; charset=utf-8"),
    "/audit.js": ("audit.js", "text/javascript; charset=utf-8"),
}
CSP = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"

DEVICE_LABELS = {
    config.MODBUS_DEVICE: "Modbus TCP",
    config.OPCUA_DEVICE: "OPC UA",
    config.MQTT_DEVICE: "MQTT",
}

HISTORY_SQL = (
    "SELECT time_bucket(make_interval(secs => %s::float8), ts) AS b, device, avg(value) "
    "FROM measurements "
    "WHERE variable = %s AND ts > now() - make_interval(mins => %s) "
    "AND quality IN ('good', 'uncertain') AND value IS NOT NULL "
    "GROUP BY b, device ORDER BY b"
)
LOG_ALARMS_SQL = (
    "SELECT id, device, variable, rule, severity, state, opened_ts, cleared_ts, opened_value, cleared_value, detail "
    "FROM alarms ORDER BY opened_ts DESC LIMIT %s"
)
LOG_PROCESS_SQL = (
    "SELECT ts, device, variable, old_value, new_value, detail FROM process_events ORDER BY ts DESC LIMIT %s"
)
TRACE_SQL = (
    "SELECT m.ts, m.value, m.quality, m.source_ts, r.raw "
    "FROM measurements m LEFT JOIN raw_log r ON r.ts = m.ts AND r.device = m.device AND r.variable = m.variable "
    "WHERE m.device = %s AND m.variable = %s ORDER BY m.ts DESC LIMIT %s"
)
LOG_SOURCE_SQL = "SELECT ts, device, state, detail FROM source_events ORDER BY ts DESC LIMIT %s"


def meta() -> dict:
    return {
        "variables": {k: {"unit": u, "description": d} for k, (u, d) in config.VARIABLES.items()},
        "devices": [{"id": d, "label": DEVICE_LABELS.get(d, d), "variables": vs} for d, vs in config.catalog().items()],
        "thresholds": [
            {"rule": t.id, "variable": t.variable, "direction": t.direction, "limit": t.limit,
             "hysteresis": t.hysteresis, "severity": t.severity}
            for t in config.THRESHOLDS
        ],
        "state_variables": sorted(config.STATE_VARIABLES),
    }


def history_bucket_s(minutes: int) -> float:
    """Segundos por punto: lo justo para no pasar de HISTORY_POINTS y nunca menos de 1 s."""
    return max(1.0, minutes * 60 / HISTORY_POINTS)


def parse_history_args(query: dict[str, list[str]]) -> tuple[str, int]:
    """Valida los parámetros de /api/history. Lanza ValueError con un mensaje legible."""
    variable = (query.get("variable") or [""])[0]
    if variable not in config.VARIABLES:
        raise ValueError(f"variable desconocida: {variable!r}")
    try:
        minutes = int((query.get("minutes") or ["10"])[0])
    except ValueError:
        raise ValueError("minutes debe ser un entero") from None
    if not 1 <= minutes <= 1440:
        raise ValueError("minutes debe estar entre 1 y 1440")
    return variable, minutes


def parse_trace_args(query: dict[str, list[str]]) -> tuple[str, str, int]:
    """Valida /api/trace: dispositivo y variable deben existir en el catálogo (nunca se pasa texto libre a la consulta)."""
    device = (query.get("device") or [""])[0]
    variable = (query.get("variable") or [""])[0]
    if variable not in config.catalog().get(device, []):
        raise ValueError(f"{device!r} no publica {variable!r}")
    try:
        n = int((query.get("n") or ["10"])[0])
    except ValueError:
        raise ValueError("n debe ser un entero") from None
    if not 1 <= n <= 200:
        raise ValueError("n debe estar entre 1 y 200")
    return device, variable, n


def _json_default(o: object) -> str:
    if isinstance(o, datetime):
        return o.isoformat()
    raise TypeError(type(o).__name__)


class WebServer:
    def __init__(self, hub: Hub, live: LiveState, settings: config.Settings, started_at: datetime | None = None,
                 store=None) -> None:  # noqa: ANN001 - Store opcional: se prueba sin base de datos
        self._hub = hub
        self._store = store
        self._live = live
        self._s = settings
        self._started = started_at or datetime.now(timezone.utc)
        self._db_slots = asyncio.Semaphore(DB_CONCURRENCY)
        self._static = {
            path: (resources.files("gateway.static").joinpath(name).read_bytes(), ctype)
            for path, (name, ctype) in STATIC.items()
        }
        self._meta = json.dumps(meta()).encode()

    # --- ciclo de vida -------------------------------------------------------------------------
    async def start(self) -> asyncio.AbstractServer:
        return await asyncio.start_server(self._client, self._s.web_host, self._s.web_port, limit=16 * 1024)

    async def run(self) -> None:
        server = await self.start()
        log.info("interfaz web en el puerto %d", self._s.web_port)
        try:
            await server.serve_forever()
        finally:
            await self.stop(server)

    async def stop(self, server: asyncio.AbstractServer) -> None:
        """Cierra sin esperar a los navegadores: una conexión SSE nunca termina por sí sola y,
        sin esto, ``wait_closed`` bloquearía el apagado del gateway."""
        server.close()
        self._live.close_all()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(server.wait_closed(), 3)

    # --- protocolo HTTP -----------------------------------------------------------------------
    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await asyncio.wait_for(self._read_request(reader), 10)
            if request is None:
                return
            method, target = request
            if method != "GET":
                await self._send(writer, 405, b'{"error":"solo GET"}', "application/json", {"Allow": "GET"})
                return
            url = urlsplit(target)
            await self._route(writer, url.path, parse_qs(url.query))
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass  # cliente que se va o petición mal formada: no es un fallo del gateway
        except Exception:  # noqa: BLE001
            log.exception("error atendiendo una petición web")
            with contextlib.suppress(Exception):
                await self._send(writer, 500, b'{"error":"error interno"}', "application/json")
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    @staticmethod
    async def _read_request(reader: asyncio.StreamReader) -> tuple[str, str] | None:
        line = (await reader.readline()).decode("latin-1").strip()
        parts = line.split(" ")
        if len(parts) != 3 or not parts[2].startswith("HTTP/"):
            return None
        for _ in range(MAX_HEADER_LINES):  # las cabeceras no se usan: se leen y se descartan
            if (await reader.readline()).strip() == b"":
                return parts[0], parts[1]
        return None

    @staticmethod
    async def _send(writer, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:  # noqa: ANN001
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed",
                  500: "Internal Server Error", 503: "Service Unavailable"}[status]
        headers = {"Content-Type": ctype, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                   "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Connection": "close"}
        headers.update(extra or {})
        head = f"HTTP/1.1 {status} {reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
        writer.write(head.encode("latin-1") + body)
        await writer.drain()

    async def _json(self, writer, payload: object, status: int = 200) -> None:  # noqa: ANN001
        await self._send(writer, status, json.dumps(payload, default=_json_default).encode(), "application/json")

    async def _route(self, writer, path: str, query: dict) -> None:  # noqa: ANN001
        if path in self._static:
            body, ctype = self._static[path]
            await self._send(writer, 200, body, ctype)
        elif path == "/api/meta":
            await self._send(writer, 200, self._meta, "application/json")
        elif path == "/api/state":
            await self._json(writer, self.snapshot())
        elif path == "/api/stream":
            await self._stream(writer)
        elif path == "/api/history":
            await self._history(writer, query)
        elif path == "/api/log":
            await self._log(writer)
        elif path == "/api/stats":
            await self._json(writer, self.stats())
        elif path == "/api/trace":
            await self._trace(writer, query)
        else:
            await self._json(writer, {"error": "no existe"}, 404)

    # --- contenido -----------------------------------------------------------------------------
    def snapshot(self) -> dict:
        return {
            "now": datetime.now(timezone.utc).isoformat(),
            "started": self._started.isoformat(),
            "devices": dict(self._hub.state),
            "samples": list(self._live.latest.values()),
            "active_alarms": [{"device": d, "variable": v, "rule": r} for d, v, r in sorted(self._hub.engine_active())],
            "clients": len(self._live),
        }

    def stats(self) -> dict:
        now = datetime.now(timezone.utc)
        devices = {}
        for device in config.catalog():
            counter = self._hub.counters.get(device, {})
            devices[device] = {"state": self._hub.state.get(device, "unknown"), "received": sum(counter.values()),
                               "by_quality": dict(counter)}
        store = self._store
        return {
            "now": now.isoformat(), "uptime_s": round((now - self._started).total_seconds(), 1),
            "devices": devices,
            "buffer": {"queued": len(self._hub.samples), "dropped": self._hub.samples.dropped},
            "store": None if store is None else {
                "connected": store.connected, "written": store.written,
                "raw_written": store.raw_written, "raw_dropped": store.raw_dropped,
            },
            "alarms_active": len(self._hub.engine_active()),
            "web_clients": len(self._live), "web_evictions": self._live.evictions,
        }

    async def _trace(self, writer, query: dict) -> None:  # noqa: ANN001
        try:
            device, variable, n = parse_trace_args(query)
        except ValueError as exc:
            await self._json(writer, {"error": str(exc)}, 400)
            return
        try:
            rows = await self._query(TRACE_SQL, device, variable, n)
        except Exception as exc:  # noqa: BLE001
            log.warning("consulta de traza fallida: %s", exc)
            await self._json(writer, {"error": "base de datos no disponible"}, 503)
            return
        await self._json(writer, {"device": device, "variable": variable, "rows": [
            {"ts": ts, "value": value, "quality": quality, "source_ts": source_ts, "raw": raw}
            for ts, value, quality, source_ts, raw in rows]})

    async def _stream(self, writer) -> None:  # noqa: ANN001
        # La suscripción y la foto se crean sin ceder el control al bucle: no se pierde ninguna novedad entre ambas.
        sub = self._live.subscribe()
        try:
            writer.write((
                "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\n"
                f"Content-Security-Policy: {CSP}\r\nX-Accel-Buffering: no\r\nConnection: close\r\n\r\n"
                "retry: 2000\n\n"
            ).encode("latin-1") + frame("snapshot", self.snapshot()).encode())
            await writer.drain()
            while True:
                try:
                    msg = await asyncio.wait_for(sub.queue.get(), KEEPALIVE_S)
                except asyncio.TimeoutError:
                    writer.write(b": keepalive\n\n")  # también detecta clientes que ya no están
                    await writer.drain()
                    continue
                if msg is None:  # expulsado por lento
                    return
                writer.write(msg.encode())
                await writer.drain()
        finally:
            self._live.unsubscribe(sub)

    async def _query(self, sql: str, *params) -> list[tuple]:  # noqa: ANN002
        import psycopg  # perezoso: la lógica del módulo se prueba sin cliente de BD

        async with self._db_slots:
            conn = await psycopg.AsyncConnection.connect(
                self._s.db_dsn, autocommit=True, connect_timeout=3, options="-c statement_timeout=5000 -c default_transaction_read_only=on"
            )
            async with conn:
                cur = await conn.execute(sql, params)
                return await cur.fetchall()

    async def _history(self, writer, query: dict) -> None:  # noqa: ANN001
        try:
            variable, minutes = parse_history_args(query)
        except ValueError as exc:
            await self._json(writer, {"error": str(exc)}, 400)
            return
        bucket = history_bucket_s(minutes)
        try:
            rows = await self._query(HISTORY_SQL, bucket, variable, minutes)
        except Exception as exc:  # noqa: BLE001
            log.warning("consulta de histórico fallida: %s", exc)
            await self._json(writer, {"error": "base de datos no disponible"}, 503)
            return
        series: dict[str, list] = {}
        for b, device, avg in rows:
            series.setdefault(device, []).append([b.timestamp() * 1000, round(avg, 3)])
        await self._json(writer, {"variable": variable, "minutes": minutes, "bucket_s": bucket, "series": series})

    async def _log(self, writer) -> None:  # noqa: ANN001
        try:
            alarms = await self._query(LOG_ALARMS_SQL, 40)
            process = await self._query(LOG_PROCESS_SQL, 30)
            source = await self._query(LOG_SOURCE_SQL, 30)
        except Exception as exc:  # noqa: BLE001
            log.warning("consulta del registro fallida: %s", exc)
            await self._json(writer, {"error": "base de datos no disponible"}, 503)
            return
        cols = ("id", "device", "variable", "rule", "severity", "state", "opened_ts", "cleared_ts",
                "opened_value", "cleared_value", "detail")
        await self._json(writer, {
            "alarms": [dict(zip(cols, r)) for r in alarms],
            "process": [dict(zip(("ts", "device", "variable", "old", "new", "detail"), r)) for r in process],
            "source": [dict(zip(("ts", "device", "state", "detail"), r)) for r in source],
        })
