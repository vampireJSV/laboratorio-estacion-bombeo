"""Modelo de planta ficticia: estación de bombeo de agua con depósito.

Sin dependencias externas. Es una simulación simplificada, NO un modelo
hidráulico real: sirve para generar señales con comportamiento creíble
(ciclos de llenado/vaciado, histéresis de bomba, inercia de presión y
temperatura) con las que probar protocolos.

Todo es ficticio. Las unidades son: nivel en %, presión en bar,
temperatura en °C, caudal en m3/h.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

CAPACITY_M3 = 200.0  # volumen del depósito al 100 %
PUMP_FLOW_M3H = 120.0  # caudal de salida con la bomba en marcha
STOP_LEVEL = 30.0  # % al que la bomba para en modo automático
DRY_RUN_LEVEL = 5.0  # % por debajo del cual la bomba se protege y para siempre
MIN_SETPOINT = 40.0
MAX_SETPOINT = 95.0


@dataclass(frozen=True)
class Snapshot:
    """Valores de proceso en un instante."""

    level: float  # %
    pressure: float  # bar
    temperature: float  # °C
    flow_in: float  # m3/h
    pump_running: bool
    setpoint: float  # % nivel de arranque de la bomba
    auto_mode: bool


class Plant:
    """Una estación de bombeo con su depósito.

    Control automático: la bomba arranca al llegar el nivel a ``setpoint`` y
    para al bajar de ``STOP_LEVEL`` (histéresis). En modo manual la bomba
    sigue ``manual_pump_cmd``, pero la protección contra marcha en seco
    siempre actúa.
    """

    def __init__(self, seed: int, setpoint: float = 70.0, level: float = 50.0) -> None:
        self._rng = random.Random(seed)
        self._t = self._rng.uniform(0, 3600.0)  # fase inicial distinta por instancia
        self.level = _clamp(level, 0.0, 100.0)
        self.setpoint = _clamp(setpoint, MIN_SETPOINT, MAX_SETPOINT)
        self.auto_mode = True
        self.manual_pump_cmd = False
        self.pump_running = False
        self.flow_in = 40.0
        self.pressure = 0.8
        self.temperature = 18.0

    def set_setpoint(self, value: float) -> float:
        """Fija la consigna dentro de límites y devuelve el valor aplicado."""
        self.setpoint = clamp_setpoint(value)
        return self.setpoint

    def step(self, dt_s: float) -> Snapshot:
        """Avanza la simulación ``dt_s`` segundos simulados."""
        if dt_s <= 0:
            raise ValueError("dt_s debe ser positivo")
        self._t += dt_s

        # Entrada de agua: base + ondulación lenta + ruido.
        self.flow_in = max(
            0.0,
            40.0 + 8.0 * math.sin(2 * math.pi * self._t / (6 * 3600.0)) + self._rng.gauss(0.0, 1.5),
        )

        self._update_pump()

        outflow = PUMP_FLOW_M3H if self.pump_running else 0.0
        delta_m3 = (self.flow_in - outflow) * dt_s / 3600.0
        self.level = _clamp(self.level + delta_m3 / CAPACITY_M3 * 100.0, 0.0, 100.0)

        # Presión y temperatura: respuesta de primer orden hacia un objetivo.
        pressure_target = (4.5 + 0.004 * (self.level - 50.0)) if self.pump_running else 0.8
        self.pressure += (pressure_target - self.pressure) * _alpha(dt_s, 60.0)
        temp_target = 18.0 + 2.0 * math.sin(2 * math.pi * self._t / 86400.0)
        temp_target += 3.0 if self.pump_running else 0.0
        self.temperature += (temp_target - self.temperature) * _alpha(dt_s, 600.0)

        return self.snapshot()

    def snapshot(self) -> Snapshot:
        """Valores actuales, con un ruido de medida pequeño en presión y temperatura."""
        return Snapshot(
            level=self.level,
            pressure=max(0.0, self.pressure + self._rng.gauss(0.0, 0.02)),
            temperature=self.temperature + self._rng.gauss(0.0, 0.05),
            flow_in=self.flow_in,
            pump_running=self.pump_running,
            setpoint=self.setpoint,
            auto_mode=self.auto_mode,
        )

    def _update_pump(self) -> None:
        if self.level <= DRY_RUN_LEVEL:
            self.pump_running = False
        elif self.auto_mode:
            if self.level >= self.setpoint:
                self.pump_running = True
            elif self.level <= STOP_LEVEL:
                self.pump_running = False
            # entre STOP_LEVEL y setpoint se mantiene el estado (histéresis)
        else:
            self.pump_running = self.manual_pump_cmd


def clamp_setpoint(value: float) -> float:
    """Limita una consigna de nivel de arranque al rango permitido."""
    return _clamp(value, MIN_SETPOINT, MAX_SETPOINT)


def _alpha(dt_s: float, tau_s: float) -> float:
    return 1.0 - math.exp(-dt_s / tau_s)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
