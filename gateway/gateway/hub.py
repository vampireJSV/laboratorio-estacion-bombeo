"""Punto de encuentro entre las fuentes (productoras) y el almacén (consumidor).

Todo ocurre en el hilo del bucle de asyncio, así que no hacen falta cerrojos. Las fuentes que
corren en otro hilo (paho) deben entrar con ``loop.call_soon_threadsafe``.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Iterable
from datetime import datetime

from gateway.model import AlarmTransition, ProcessEvent, Quality, Sample, SourceEvent

log = logging.getLogger("gateway.hub")


class SampleBuffer:
    """Cola acotada: si se llena, descarta lo MÁS ANTIGUO (importa más el dato reciente)."""

    def __init__(self, maxlen: int) -> None:
        if maxlen < 1:
            raise ValueError("maxlen debe ser >= 1")
        self._items: deque[Sample] = deque()
        self._maxlen = maxlen
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._items)

    def add(self, sample: Sample) -> None:
        self._items.append(sample)
        self._trim()

    def take(self, n: int) -> list[Sample]:
        return [self._items.popleft() for _ in range(min(n, len(self._items)))]

    def requeue_front(self, batch: Iterable[Sample]) -> None:
        """Devuelve al principio un lote que no se pudo escribir, conservando su orden."""
        self._items.extendleft(reversed(list(batch)))
        self._trim()

    def _trim(self) -> None:
        while len(self._items) > self._maxlen:
            self._items.popleft()
            self.dropped += 1


class Hub:
    """Recibe muestras y eventos; recuerda el estado de cada dispositivo.

    ``catalog`` es {dispositivo: [variables]}: sirve para generar muestras NO_COMM de todas las
    variables de un dispositivo cuando su fuente cae.
    """

    def __init__(self, catalog: dict[str, list[str]], buffer_size: int = 50_000) -> None:
        self._catalog = catalog
        self.samples = SampleBuffer(buffer_size)
        self.events: deque[SourceEvent] = deque(maxlen=10_000)
        self.transitions: deque[AlarmTransition] = deque(maxlen=10_000)  # aperturas/cierres de alarma
        self.process_events: deque[ProcessEvent] = deque(maxlen=10_000)  # cambios de estado del proceso
        self.state: dict[str, str] = {}  # dispositivo -> "up" | "down"
        self._engine = None  # AlarmEngine opcional

    def attach_engine(self, engine) -> None:  # noqa: ANN001 - evita importar el motor aquí
        self._engine = engine

    def engine_active(self) -> frozenset:
        return self._engine.active if self._engine is not None else frozenset()

    def record(self, item: AlarmTransition | ProcessEvent) -> None:
        """Destino del motor de alarmas: lo que produce se encola para que el almacén lo persista."""
        if isinstance(item, AlarmTransition):
            self.transitions.append(item)
            log.warning("ALARMA %s %s/%s %s: %s", item.kind.upper(), item.device, item.variable, item.rule, item.detail)
        else:
            self.process_events.append(item)

    def _engine_call(self, method: str, *args) -> None:  # noqa: ANN002
        """Un fallo en la lógica de alarmas NUNCA debe interrumpir la adquisición de datos."""
        if self._engine is None:
            return
        try:
            getattr(self._engine, method)(*args)
        except Exception:  # noqa: BLE001
            log.exception("error en el motor de alarmas (%s); se sigue adquiriendo", method)

    def emit(self, sample: Sample) -> None:
        self.samples.add(sample)
        self._engine_call("on_sample", sample)

    def tick(self, now: datetime) -> None:
        self._engine_call("tick", now)

    def source_up(self, device: str, now: datetime, detail: str = "") -> None:
        if self.state.get(device) == "up":
            return
        self.state[device] = "up"
        self.events.append(SourceEvent(now, device, "up", detail))
        self._engine_call("on_source_state", device, "up", now)
        log.info("%s: comunicación establecida %s", device, detail)

    def source_down(self, device: str, now: datetime, detail: str = "") -> None:
        """Marca el dispositivo como caído. Idempotente: solo la primera vez genera evento y NO_COMM."""
        if self.state.get(device) == "down":
            return
        self.state[device] = "down"
        self.events.append(SourceEvent(now, device, "down", detail))
        for variable in self._catalog.get(device, []):
            self.samples.add(Sample(device, variable, None, Quality.NO_COMM, now))
        self._engine_call("on_source_state", device, "down", now)
        log.warning("%s: SIN COMUNICACIÓN (%s)", device, detail)
