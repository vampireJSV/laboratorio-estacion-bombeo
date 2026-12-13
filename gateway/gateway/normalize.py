"""Reglas de normalización de calidad y de payloads. Funciones puras, con pruebas."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

from gateway.model import Quality

# Cuánto adelantado respecto al reloj del gateway se tolera en la hora que declara una fuente.
MAX_FUTURE_SKEW = timedelta(seconds=5)


def quality_from_opcua_status(code: int) -> Quality:
    """Los 2 bits altos del StatusCode de OPC UA son la gravedad: 00 bueno, 01 incierto, 1x malo."""
    severity = (code >> 30) & 0b11
    if severity == 0:
        return Quality.GOOD
    if severity == 1:
        return Quality.UNCERTAIN
    return Quality.BAD


def coerce_value(value: object) -> float | None:
    """Convierte a float (los booleanos a 0/1). Devuelve None si no es un número finito."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def parse_iso_timestamp(text: object) -> datetime | None:
    """ISO 8601 con zona horaria → UTC. Sin zona o ilegible → None (no se adivina la zona)."""
    if not isinstance(text, str):
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def parse_mqtt_payload(
    payload: bytes, retained: bool, now: datetime
) -> tuple[float | None, datetime | None, Quality]:
    """Interpreta un payload JSON ``{"value": …, "ts": "…"}`` del simulador.

    Devuelve (valor, hora de la fuente, calidad):
    - JSON ilegible o sin valor numérico         → (None, None, BAD)
    - mensaje retenido (último valor conocido)   → calidad UNCERTAIN como mucho
    - hora de la fuente ausente o con zona rota  → se conserva el valor, sin hora de la fuente
    - hora de la fuente en el futuro             → UNCERTAIN y se descarta esa hora
    """
    try:
        body = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return None, None, Quality.BAD
    if not isinstance(body, dict):
        return None, None, Quality.BAD

    value = coerce_value(body.get("value"))
    if value is None:
        return None, None, Quality.BAD

    quality = Quality.GOOD
    source_ts = parse_iso_timestamp(body.get("ts"))
    if source_ts is not None and source_ts > now + MAX_FUTURE_SKEW:
        source_ts = None
        quality = Quality.UNCERTAIN
    if retained:
        quality = Quality.UNCERTAIN
    return value, source_ts, quality
