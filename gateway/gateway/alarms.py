"""Motor de eventos y alarmas. Lógica pura (sin red ni base de datos), con pruebas.

Tres familias:

1. Umbrales con histéresis y retardo de entrada (``ThresholdRule``).
     alta:  se abre si valor >= límite durante ``on_delay_s``; se cierra si valor <= límite - histéresis.
     baja:  se abre si valor <= límite durante ``on_delay_s``; se cierra si valor >= límite + histéresis.
   Solo evalúan muestras de calidad GOOD. Si el dispositivo cae, el retardo en curso se descarta (no se puede
   confirmar) pero una alarma YA activa se mantiene: no se puede afirmar que el problema haya desaparecido.

2. Pérdida de señal.
     comm_loss  (dispositivo)  conexión caída más de ``comm_loss_delay_s``. Un microcorte no alarma.
     stale      (variable)     sin dato válido durante más de ``stale_after_s`` con el dispositivo conectado.
                               Solo se configura donde la fuente envía de forma periódica: en OPC UA (solo
                               cambios) "sin datos" es normal y daría falsas alarmas.

3. Cambios de estado (``ProcessEvent``): una variable de estado (bomba, modo) cambia de valor.

El tiempo de la lógica es el de las muestras (``Sample.ts``) y el que se pasa a ``tick``: nada llama a
``datetime.now`` aquí, así las pruebas son deterministas.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from gateway.model import AlarmTransition, ProcessEvent, Quality, Sample

COMM_LOSS = "comm_loss"
STALE = "stale"
DEVICE_WIDE = "*"

Key = tuple[str, str, str]  # (dispositivo, variable, regla)


@dataclass(frozen=True, slots=True)
class ThresholdRule:
    id: str
    variable: str
    direction: str  # "high" | "low"
    limit: float
    hysteresis: float
    severity: str = "warning"
    on_delay_s: float = 3.0

    def __post_init__(self) -> None:
        if self.direction not in ("high", "low"):
            raise ValueError("direction debe ser 'high' o 'low'")
        if self.hysteresis < 0 or self.on_delay_s < 0:
            raise ValueError("hysteresis y on_delay_s no pueden ser negativos")

    def breached(self, value: float) -> bool:
        return value >= self.limit if self.direction == "high" else value <= self.limit

    def recovered(self, value: float) -> bool:
        if self.direction == "high":
            return value <= self.limit - self.hysteresis
        return value >= self.limit + self.hysteresis


@dataclass(frozen=True)
class AlarmConfig:
    thresholds: tuple[ThresholdRule, ...] = ()
    stale_after_s: dict[str, dict[str, float]] = field(default_factory=dict)  # dispositivo -> variable -> s
    comm_loss_delay_s: float = 5.0
    state_variables: frozenset[str] = frozenset()


Sink = Callable[[AlarmTransition | ProcessEvent], None]


class AlarmEngine:
    def __init__(self, config: AlarmConfig, sink: Sink) -> None:
        self._cfg = config
        self._sink = sink
        self._active: set[Key] = set()
        self._device_state: dict[str, str] = {}
        self._down_since: dict[str, datetime] = {}
        self._pending: dict[Key, datetime] = {}  # umbral: desde cuándo está en incumplimiento
        self._last_value: dict[tuple[str, str], float] = {}  # último valor GOOD
        self._last_fresh: dict[tuple[str, str], datetime] = {}  # último dato válido (GOOD o UNCERTAIN)
        self._prev_state: dict[tuple[str, str], float] = {}  # último valor de variables de estado
        self._gap: set[tuple[str, str]] = set()  # variables de estado cuyo valor puede haber cambiado sin que lo viéramos
        self._rules_by_var: dict[str, list[ThresholdRule]] = {}
        for rule in config.thresholds:
            self._rules_by_var.setdefault(rule.variable, []).append(rule)

    # ------------------------------------------------------------------ API pública

    @property
    def active(self) -> frozenset[Key]:
        return frozenset(self._active)

    def restore(self, active: Iterable[Key], now: datetime | None = None) -> None:
        """Alarmas que la base de datos tiene activas (tras reiniciar el gateway).

        Al arrancar, las fuentes y la base de datos se conectan EN PARALELO, así que el dispositivo puede
        haberse declarado "up" antes de que llegue esta restauración. Como esa notificación no se repite, hay que
        reconciliar aquí: una pérdida de comunicación restaurada de un dispositivo que ya está conectado se cierra
        ahora, o quedaría activa para siempre. (Los umbrales y "sin datos" se resuelven solos con las muestras.)
        """
        self._active.update(active)
        if now is None:
            return
        for device, variable, rule in list(self._active):
            if rule == COMM_LOSS and self._device_state.get(device) == "up":
                self._clear((device, variable, rule), now, None, "comunicación ya restablecida al restaurar")

    def on_sample(self, s: Sample) -> None:
        pair = (s.device, s.variable)
        if s.value is not None and s.quality in (Quality.GOOD, Quality.UNCERTAIN):
            self._last_fresh[pair] = s.ts
            self._clear((s.device, s.variable, STALE), s.ts, s.value, "dato válido recibido")
        if s.quality is not Quality.GOOD or s.value is None:
            return
        self._last_value[pair] = s.value
        self._state_change(s)
        for rule in self._rules_by_var.get(s.variable, ()):
            self._evaluate(rule, s.device, s.value, s.ts)

    def on_source_state(self, device: str, state: str, ts: datetime) -> None:
        if state == "down":
            self._device_state[device] = "down"
            self._down_since.setdefault(device, ts)
            self._gap.update(pair for pair in self._prev_state if pair[0] == device)
            for key in [k for k in self._pending if k[0] == device]:
                del self._pending[key]
            for key in [k for k in self._active if k[0] == device and k[2] == STALE]:
                self._clear(key, ts, None, "superada por pérdida de comunicación")
        elif state == "up":
            self._device_state[device] = "up"
            self._down_since.pop(device, None)
            self._clear((device, DEVICE_WIDE, COMM_LOSS), ts, None, "comunicación restablecida")
            for variable in self._cfg.stale_after_s.get(device, {}):  # periodo de gracia tras reconectar
                self._last_fresh[(device, variable)] = ts

    def tick(self, now: datetime) -> None:
        """Situaciones en las que NO llegan muestras: retardos que vencen, comunicación y datos caducados."""
        for key, since in list(self._pending.items()):
            device, variable, rule_id = key
            rule = self._rule(rule_id)
            value = self._last_value.get((device, variable))
            if rule and value is not None and self._device_state.get(device) != "down" and rule.breached(value):
                self._maybe_raise_threshold(rule, device, value, since, now)

        for device, since in self._down_since.items():
            if (now - since).total_seconds() >= self._cfg.comm_loss_delay_s:
                self._raise(
                    (device, DEVICE_WIDE, COMM_LOSS), "critical", now, None,
                    f"sin comunicación desde hace {(now - since).total_seconds():.0f} s",
                )

        for device, variables in self._cfg.stale_after_s.items():
            if self._device_state.get(device) != "up":
                continue
            for variable, max_age in variables.items():
                last = self._last_fresh.get((device, variable))
                if last is not None and (now - last).total_seconds() > max_age:
                    self._raise(
                        (device, variable, STALE), "warning", now, None,
                        f"sin dato válido desde hace {(now - last).total_seconds():.0f} s (máx. {max_age:g} s)",
                    )

    # ------------------------------------------------------------------ internos

    def _rule(self, rule_id: str) -> ThresholdRule | None:
        return next((r for r in self._cfg.thresholds if r.id == rule_id), None)

    def _evaluate(self, rule: ThresholdRule, device: str, value: float, ts: datetime) -> None:
        key = (device, rule.variable, rule.id)
        if key in self._active:
            self._pending.pop(key, None)
            if rule.recovered(value):
                self._clear(key, ts, value, self._describe(rule, "recuperado", value))
            return
        if not rule.breached(value):
            self._pending.pop(key, None)
            return
        since = self._pending.setdefault(key, ts)
        self._maybe_raise_threshold(rule, device, value, since, ts)

    def _maybe_raise_threshold(self, rule: ThresholdRule, device: str, value: float, since: datetime, now: datetime) -> None:
        if (now - since).total_seconds() >= rule.on_delay_s:
            key = (device, rule.variable, rule.id)
            self._pending.pop(key, None)
            self._raise(key, rule.severity, now, value, self._describe(rule, "superado", value))

    @staticmethod
    def _describe(rule: ThresholdRule, what: str, value: float) -> str:
        sense = "máximo" if rule.direction == "high" else "mínimo"
        return f"{rule.variable} {what}: {value:g} ({sense} {rule.limit:g}, histéresis {rule.hysteresis:g})"

    def _state_change(self, s: Sample) -> None:
        if s.variable not in self._cfg.state_variables:
            return
        pair = (s.device, s.variable)
        previous = self._prev_state.get(pair)
        if previous is not None and s.value != previous:
            detail = "observado tras una pérdida de comunicación" if pair in self._gap else ""
            self._sink(ProcessEvent(s.ts, s.device, s.variable, previous, s.value, detail))
        self._prev_state[pair] = s.value  # type: ignore[assignment]
        self._gap.discard(pair)

    def _raise(self, key: Key, severity: str, ts: datetime, value: float | None, detail: str) -> None:
        if key in self._active:
            return
        self._active.add(key)
        device, variable, rule = key
        self._sink(AlarmTransition(ts, "raise", device, variable, rule, severity, value, detail))

    def _clear(self, key: Key, ts: datetime, value: float | None, detail: str) -> None:
        if key not in self._active:
            return
        self._active.discard(key)
        device, variable, rule = key
        self._sink(AlarmTransition(ts, "clear", device, variable, rule, self._severity_of(rule), value, detail))

    def _severity_of(self, rule_id: str) -> str:
        if rule_id == COMM_LOSS:
            return "critical"
        if rule_id == STALE:
            return "warning"
        rule = self._rule(rule_id)
        return rule.severity if rule else "warning"
