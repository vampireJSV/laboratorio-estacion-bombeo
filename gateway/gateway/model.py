"""Modelo común de datos: lo que el gateway produce, sea cual sea el protocolo de origen."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime


class Quality(str, enum.Enum):
    """Calidad del dato, en cuatro niveles propios (no son los códigos de ningún protocolo).

    GOOD       dato vivo y fiable.
    UNCERTAIN  hay valor pero no es de fiar: último valor conocido (MQTT retenido),
               marca de tiempo de la fuente incoherente, calidad "incierta" de OPC UA.
    BAD        la fuente respondió pero el dato no es válido (excepción Modbus, StatusCode malo,
               payload ilegible). No hay valor utilizable.
    NO_COMM    no hay comunicación con la fuente. No hay valor.
    """

    GOOD = "good"
    UNCERTAIN = "uncertain"
    BAD = "bad"
    NO_COMM = "no_comm"


@dataclass(frozen=True, slots=True)
class Sample:
    """Una medida normalizada.

    ``ts``         cuándo la registró el gateway (siempre presente, UTC).
    ``source_ts``  cuándo dice la fuente que la midió (solo OPC UA y MQTT; Modbus no la tiene).
    ``value``      ``None`` cuando la calidad es BAD o NO_COMM.
    Los booleanos se guardan como 0.0 / 1.0.
    """

    device: str
    variable: str
    value: float | None
    quality: Quality
    ts: datetime
    source_ts: datetime | None = None


@dataclass(frozen=True, slots=True)
class SourceEvent:
    """Cambio de estado de comunicación de un dispositivo."""

    ts: datetime
    device: str
    state: str  # "up" | "down"
    detail: str
