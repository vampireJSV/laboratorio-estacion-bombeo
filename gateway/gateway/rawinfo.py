"""Evidencia "en crudo" para auditoría: qué entregó la fuente y qué regla se aplicó.

Cada fuente adjunta a la muestra un diccionario pequeño y legible. Nivel de lo "crudo": el de la APLICACIÓN
(lo que la librería entrega al gateway: registros, DataValue, payload), no los bytes del cable; para esos,
ver ``scripts/audit_wire.py``. Funciones puras, con pruebas.

Todo lo que sale de aquí se guarda en una columna ``jsonb``: por eso se sanea (``json_safe``). Un NaN o un
carácter NUL en un texto harían fallar la inserción, y un fallo repetido bloquearía el almacén.
"""

from __future__ import annotations

import math
from datetime import datetime

from gateway.decoders import ModbusVar, ReadBlock
from gateway.model import Quality

MAX_TEXT = 300
FUNCTION_CODE = {"coil": 1, "discrete": 2, "holding": 3, "input": 4}


def json_safe(value: object, depth: int = 0) -> object:
    """Reduce cualquier cosa a tipos que Postgres/JSON aceptan: sin NaN/Inf, sin NUL, con tamaño acotado."""
    if value is None or isinstance(value, (bool, int, str)):
        if isinstance(value, str):
            return value.replace("\x00", "\\x00")[:MAX_TEXT]
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if depth < 3 and isinstance(value, (list, tuple)):
        return [json_safe(v, depth + 1) for v in value[:64]]
    if depth < 3 and isinstance(value, dict):
        return {str(k).replace("\x00", "\\x00")[:60]: json_safe(v, depth + 1) for k, v in list(value.items())[:32]}
    return json_safe(repr(value), depth + 1)


# --- Modbus ---------------------------------------------------------------------------------------
def modbus_rule(var: ModbusVar) -> str:
    if var.kind == "bool":
        return "bit → 0/1"
    if var.kind == "f32":
        order = "ABCD (palabra alta primero)" if var.word_order == "big" else "CDAB (palabra baja primero)"
        return f"float32 IEEE-754, orden {order}"
    base = "u16" if var.kind == "u16" else "i16 (complemento a dos)"
    return base if var.scale == 1 else f"{base} ÷ {var.scale:g}"


def _read_text(block: ReadBlock) -> str:
    return f"FC{FUNCTION_CODE[block.table]:02d} inicio={block.start} cantidad={block.count}"


def modbus_raw(block: ReadBlock, var: ModbusVar, raw: list) -> dict:
    is_bits = block.table in ("coil", "discrete")
    items = [int(bool(x)) if is_bits else int(x) & 0xFFFF for x in raw]
    return {
        "p": "modbus", "read": _read_text(block), "address": var.address,
        "raw": items, "hex": " ".join(str(i) if is_bits else f"{i:04X}" for i in items),
        "rule": modbus_rule(var),
    }


def modbus_exception_raw(block: ReadBlock, code: object) -> dict:
    return {"p": "modbus", "read": _read_text(block), "exception": json_safe(code),
            "decision": "el equipo respondió con una excepción Modbus → calidad bad, sin valor"}


def modbus_decode_error_raw(block: ReadBlock, var: ModbusVar, raw: list, error: str) -> dict:
    d = modbus_raw(block, var, raw)
    d["error"] = json_safe(error)
    d["decision"] = "no se pudo decodificar → calidad bad, sin valor"
    return d


# --- OPC UA ---------------------------------------------------------------------------------------
def opcua_decision(quality: Quality, severity: int, numeric: bool) -> str:
    if not numeric and severity == 0:
        return "StatusCode bueno pero el valor no es un número finito → bad, sin valor"
    names = {0: "bueno", 1: "incierto"}
    sev = names.get(severity, "malo")
    return f"StatusCode con gravedad {severity} ({sev}) → {quality.value}" + ("" if quality in (Quality.GOOD, Quality.UNCERTAIN) else ", sin valor")


def opcua_raw(node_id: str, path: str, value: object, status: int, status_name: str | None,
              source_ts: datetime | None, server_ts: datetime | None, quality: Quality, numeric: bool) -> dict:
    return {
        "p": "opcua", "node": node_id, "path": path, "value": json_safe(value), "type": type(value).__name__,
        "status": f"0x{status:08X}", "status_name": json_safe(status_name),
        "source_ts": json_safe(source_ts), "server_ts": json_safe(server_ts),
        "decision": opcua_decision(quality, (status >> 30) & 0b11, numeric),
    }


# --- MQTT -----------------------------------------------------------------------------------------
def mqtt_decision(quality: Quality, retained: bool) -> str:
    if quality is Quality.BAD:
        return "payload ilegible o sin valor numérico → bad, sin valor"
    if retained:
        return "mensaje retenido (último valor conocido, no es telemetría viva) → uncertain"
    if quality is Quality.UNCERTAIN:
        return "la hora declarada por el sensor está en el futuro → uncertain"
    return "JSON válido con valor numérico, no retenido → good"


def mqtt_raw(topic: str, payload: bytes, retained: bool, qos: int, quality: Quality) -> dict:
    return {
        "p": "mqtt", "topic": json_safe(topic), "payload": json_safe(payload.decode("utf-8", errors="replace")),
        "bytes": len(payload), "retain": retained, "qos": qos, "decision": mqtt_decision(quality, retained),
    }


def event_raw(kind: str, detail: str) -> dict:
    """Muestras sintéticas NO_COMM: no hay dato de la fuente, pero sí un motivo."""
    return {"event": kind, "detail": json_safe(detail),
            "decision": "dispositivo sin comunicación → no_comm, sin valor (se genera una muestra por variable)"}
