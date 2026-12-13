"""Decodificación de registros Modbus según la configuración de cada variable.

Es propia del gateway (no importa nada de los simuladores): en un caso real, el gateway solo
dispone del mapa de registros del fabricante. Funciones puras, con pruebas.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModbusVar:
    """Cómo se obtiene una variable de una tabla Modbus.

    table      "input" | "holding" (registros) · "coil" | "discrete" (bits)
    address    dirección base 0, como viaja en el PDU
    kind       "u16" | "i16" | "f32" | "bool"
    scale      el valor real es crudo / scale (solo u16 e i16)
    word_order "big" (ABCD) o "little" (CDAB), solo f32
    """

    name: str
    table: str
    address: int
    kind: str
    scale: float = 1.0
    word_order: str = "big"

    @property
    def width(self) -> int:
        """Número de registros (o bits) que ocupa."""
        return 2 if self.kind == "f32" else 1


def decode(var: ModbusVar, raw: list[int] | list[bool]) -> float:
    """``raw`` son exactamente ``var.width`` elementos ya extraídos de la respuesta."""
    if len(raw) != var.width:
        raise ValueError(f"{var.name}: se esperaban {var.width} elementos y llegaron {len(raw)}")
    if var.kind == "bool":
        return 1.0 if raw[0] else 0.0
    if var.kind == "u16":
        return (raw[0] & 0xFFFF) / var.scale
    if var.kind == "i16":
        value = raw[0] & 0xFFFF
        return (value - 0x10000 if value & 0x8000 else value) / var.scale
    if var.kind == "f32":
        high, low = (raw[0], raw[1]) if var.word_order == "big" else (raw[1], raw[0])
        value = struct.unpack(">f", struct.pack(">HH", high & 0xFFFF, low & 0xFFFF))[0]
        if not math.isfinite(value):
            raise ValueError(f"{var.name}: float32 no finito (¿orden de palabras equivocado?)")
        return value
    raise ValueError(f"tipo desconocido: {var.kind}")


@dataclass(frozen=True, slots=True)
class ReadBlock:
    """Una lectura Modbus que cubre varias variables contiguas de una misma tabla."""

    table: str
    start: int
    count: int
    variables: tuple[ModbusVar, ...]

    def slice_for(self, var: ModbusVar, data: list) -> list:
        offset = var.address - self.start
        return data[offset : offset + var.width]


def plan_reads(variables: list[ModbusVar], max_gap: int = 0) -> list[ReadBlock]:
    """Agrupa variables de la misma tabla en el menor número de lecturas.

    Variables separadas por más de ``max_gap`` posiciones vacías van en lecturas distintas
    (leer huecos puede dar excepción si no existen en el equipo).
    """
    blocks: list[ReadBlock] = []
    for table in dict.fromkeys(v.table for v in variables):
        group = sorted((v for v in variables if v.table == table), key=lambda v: v.address)
        current: list[ModbusVar] = []
        for v in group:
            current_end = max(c.address + c.width for c in current) if current else 0
            if current and v.address - current_end > max_gap:
                blocks.append(_block(table, current))
                current = []
            current.append(v)
        if current:
            blocks.append(_block(table, current))
    return blocks


def _block(table: str, variables: list[ModbusVar]) -> ReadBlock:
    start = variables[0].address
    end = max(v.address + v.width for v in variables)
    return ReadBlock(table=table, start=start, count=end - start, variables=tuple(variables))
