"""Mapa de registros Modbus del PLC simulado y su (de)codificación.

Módulo puro (solo ``struct``): se prueba sin pymodbus ni red.

Dirección = base 0, tal y como viaja en el PDU de Modbus (no la notación
"4xxxx" de algunos fabricantes).

    Tipo (código de función lectura)      Dir.  Variable          Codificación
    ------------------------------------  ----  ----------------  -----------------------------
    Coils (01 / escritura 05, 15)         0     auto_mode         0/1 (RW)
                                          1     manual_pump_cmd   0/1 (RW)
    Discrete inputs (02)                  0     pump_running      0/1 (RO)
    Input registers (04)                  0     level             uint16, % x10
                                          1     pressure          uint16, bar x100
                                          2     temperature       int16 (complemento a 2), °C x10
                                          3-4   flow_in           float32 IEEE754, m3/h,
                                                                  palabras en orden alto-bajo (ABCD)
    Holding registers (03 / 06, 16)       0     setpoint          uint16, % x10 (RW)
"""

from __future__ import annotations

import struct

# Coils
COIL_AUTO_MODE = 0
COIL_MANUAL_PUMP_CMD = 1
# Discrete inputs
DI_PUMP_RUNNING = 0
# Input registers
IR_LEVEL = 0
IR_PRESSURE = 1
IR_TEMPERATURE = 2
IR_FLOW_IN = 3  # ocupa 3 y 4
IR_COUNT = 5
# Holding registers
HR_SETPOINT = 0

SCALE_LEVEL = 10  # % -> décimas de %
SCALE_PRESSURE = 100  # bar -> centésimas de bar
SCALE_TEMPERATURE = 10  # °C -> décimas de °C
SCALE_SETPOINT = 10

U16_MAX = 0xFFFF
I16_MIN, I16_MAX = -0x8000, 0x7FFF


def encode_u16(value: float, scale: int) -> int:
    """Escala y satura a uint16 (redondeo al entero más cercano)."""
    return max(0, min(U16_MAX, round(value * scale)))


def decode_u16(raw: int, scale: int) -> float:
    return raw / scale


def encode_i16(value: float, scale: int) -> int:
    """Escala y devuelve el registro en bruto (0..65535) con signo en complemento a 2."""
    signed = max(I16_MIN, min(I16_MAX, round(value * scale)))
    return signed & 0xFFFF


def decode_i16(raw: int, scale: int) -> float:
    signed = raw - 0x10000 if raw & 0x8000 else raw
    return signed / scale


def encode_float32(value: float, word_order: str = "big") -> list[int]:
    """float32 -> dos registros. ``big``: palabra alta primero (ABCD); ``little``: CDAB."""
    high, low = struct.unpack(">HH", struct.pack(">f", value))
    return [high, low] if word_order == "big" else [low, high]


def decode_float32(registers: list[int], word_order: str = "big") -> float:
    if len(registers) != 2:
        raise ValueError("float32 necesita exactamente 2 registros")
    high, low = registers if word_order == "big" else (registers[1], registers[0])
    return struct.unpack(">f", struct.pack(">HH", high, low))[0]


def encode_input_registers(level: float, pressure: float, temperature: float, flow_in: float) -> list[int]:
    """Los 5 input registers en orden de dirección."""
    return [
        encode_u16(level, SCALE_LEVEL),
        encode_u16(pressure, SCALE_PRESSURE),
        encode_i16(temperature, SCALE_TEMPERATURE),
        *encode_float32(flow_in),
    ]


def decode_input_registers(regs: list[int]) -> dict[str, float]:
    if len(regs) != IR_COUNT:
        raise ValueError(f"se esperaban {IR_COUNT} registros, llegaron {len(regs)}")
    return {
        "level": decode_u16(regs[IR_LEVEL], SCALE_LEVEL),
        "pressure": decode_u16(regs[IR_PRESSURE], SCALE_PRESSURE),
        "temperature": decode_i16(regs[IR_TEMPERATURE], SCALE_TEMPERATURE),
        "flow_in": decode_float32(regs[IR_FLOW_IN : IR_FLOW_IN + 2]),
    }
