"""Fuente Modbus TCP: sondeo periódico (polling) del "PLC".

Modbus no trae marca de tiempo ni calidad, así que:
- ``ts`` es la hora a la que se recibió la respuesta;
- la calidad se DERIVA: respuesta correcta → GOOD; excepción Modbus (el equipo respondió con error)
  → BAD solo para las variables de ese bloque; fallo de comunicación → el dispositivo entero NO_COMM.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException
from pymodbus.pdu import ExceptionResponse

from gateway import config
from gateway.backoff import Backoff
from gateway.decoders import ReadBlock, decode, plan_reads
from gateway.hub import Hub
from gateway.model import Quality, Sample
from gateway.rawinfo import modbus_decode_error_raw, modbus_exception_raw, modbus_raw

log = logging.getLogger("gateway.modbus")
DEVICE = config.MODBUS_DEVICE


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _read_block(client: AsyncModbusTcpClient, block: ReadBlock, unit: int):
    kwargs = {"count": block.count, "device_id": unit}
    if block.table == "input":
        return await client.read_input_registers(block.start, **kwargs)
    if block.table == "holding":
        return await client.read_holding_registers(block.start, **kwargs)
    if block.table == "coil":
        return await client.read_coils(block.start, **kwargs)
    if block.table == "discrete":
        return await client.read_discrete_inputs(block.start, **kwargs)
    raise ValueError(f"tabla desconocida: {block.table}")


async def _poll_once(client: AsyncModbusTcpClient, blocks: list[ReadBlock], unit: int, hub: Hub) -> None:
    for block in blocks:
        response = await _read_block(client, block, unit)
        now = _now()
        if isinstance(response, ExceptionResponse):
            # El equipo respondió, pero rechazó la lectura: dato malo, comunicación viva.
            log.warning("excepción Modbus %s en %s %d..%d", response.exception_code, block.table, block.start,
                        block.start + block.count - 1)
            for var in block.variables:
                hub.emit(Sample(DEVICE, var.name, None, Quality.BAD, now, raw=modbus_exception_raw(block, response.exception_code)))
            continue
        if response.isError():
            # Timeout o error de transporte: no hay comunicación.
            raise ConnectionError(f"lectura fallida ({block.table} {block.start}): {response}")
        data = list(response.registers) if block.table in ("input", "holding") else list(response.bits)
        for var in block.variables:
            piece = block.slice_for(var, data)
            try:
                value = decode(var, piece)
            except ValueError as exc:
                log.warning("no se pudo decodificar %s: %s", var.name, exc)
                hub.emit(Sample(DEVICE, var.name, None, Quality.BAD, now, raw=modbus_decode_error_raw(block, var, piece, str(exc))))
                continue
            hub.emit(Sample(DEVICE, var.name, value, Quality.GOOD, now, raw=modbus_raw(block, var, piece)))


async def run(settings: config.Settings, hub: Hub) -> None:
    blocks = plan_reads(config.MODBUS_VARS)
    backoff = Backoff()
    while True:
        # reconnect_delay=0 desactiva la reconexión interna de pymodbus: la gestionamos aquí, con registro.
        client = AsyncModbusTcpClient(
            settings.modbus_host, port=settings.modbus_port, timeout=settings.io_timeout_s,
            retries=0, reconnect_delay=0,
        )
        try:
            await client.connect()
            if not client.connected:
                raise ConnectionError(f"no se pudo conectar a {settings.modbus_host}:{settings.modbus_port}")
            hub.source_up(DEVICE, _now(), f"{settings.modbus_host}:{settings.modbus_port} unit {settings.modbus_unit}")
            backoff.reset()
            while True:
                started = time.monotonic()
                await _poll_once(client, blocks, settings.modbus_unit, hub)
                await asyncio.sleep(max(0.0, settings.modbus_poll_s - (time.monotonic() - started)))
        except asyncio.CancelledError:
            raise
        except (ModbusException, ConnectionError, OSError, asyncio.TimeoutError) as exc:
            hub.source_down(DEVICE, _now(), f"{type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 - un fallo inesperado no debe dejar el dispositivo "vivo"
            log.exception("error inesperado en la fuente Modbus")
            hub.source_down(DEVICE, _now(), f"inesperado {type(exc).__name__}: {exc}")
        finally:
            client.close()
        await asyncio.sleep(backoff.next_delay())
