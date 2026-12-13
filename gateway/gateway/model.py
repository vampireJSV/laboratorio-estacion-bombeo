"""Modelo común de datos: lo que el gateway produce, sea cual sea el protocolo de origen."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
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
    ``raw``        evidencia para auditoría: lo que la fuente entregó ANTES de decodificar y la regla aplicada.
                   No participa en la igualdad ni en el hash de la muestra.
    """

    device: str
    variable: str
    value: float | None
    quality: Quality
    ts: datetime
    source_ts: datetime | None = None
    raw: dict | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class AlarmTransition:
    """Apertura ("raise") o cierre ("clear") de una alarma.

    ``variable`` es "*" cuando la alarma afecta al dispositivo entero (pérdida de comunicación).
    """

    ts: datetime
    kind: str  # "raise" | "clear"
    device: str
    variable: str
    rule: str
    severity: str  # "warning" | "critical"
    value: float | None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ProcessEvent:
    """Cambio de estado del proceso (p. ej. bomba parada → en marcha). No es una alarma."""

    ts: datetime
    device: str
    variable: str
    old_value: float
    new_value: float
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SourceEvent:
    """Cambio de estado de comunicación de un dispositivo."""

    ts: datetime
    device: str
    state: str  # "up" | "down"
    detail: str
