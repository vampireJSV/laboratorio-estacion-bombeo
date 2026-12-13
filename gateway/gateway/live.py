"""Estado en vivo y reparto de eventos a los navegadores conectados (SSE).

El Hub avisa aquí de cada muestra, cambio de dispositivo, alarma y evento de proceso. LiveState
guarda el ÚLTIMO valor de cada variable (para la foto inicial) y reparte cada novedad ya
serializada a los suscriptores.

Un cliente lento no puede frenar al gateway: cada suscriptor tiene una cola acotada y, si se llena,
se le expulsa (el navegador reconecta solo y recibe una foto nueva). Todo corre en el hilo del bucle
de asyncio, igual que el Hub.
"""

from __future__ import annotations

import asyncio
import json
import logging

from gateway.model import AlarmTransition, ProcessEvent, Sample

log = logging.getLogger("gateway.live")

QUEUE_SIZE = 500


def sample_dict(s: Sample) -> dict:
    return {
        "device": s.device,
        "variable": s.variable,
        "value": s.value,
        "quality": s.quality.value,
        "ts": s.ts.isoformat(),
        "source_ts": s.source_ts.isoformat() if s.source_ts else None,
        "raw": s.raw,
    }


def frame(event: str, data: object) -> str:
    """Un mensaje SSE: ``event:`` + ``data:`` en UNA línea (el JSON no contiene saltos de línea)."""
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


class Subscription:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.evicted = False

    def evict(self) -> None:
        """Vacía la cola y deja un ``None``: el manejador del cliente lo ve y cierra la conexión."""
        self.evicted = True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)


class LiveState:
    def __init__(self) -> None:
        self.latest: dict[tuple[str, str], dict] = {}
        self._subs: set[Subscription] = set()
        self.evictions = 0

    def __len__(self) -> int:  # número de clientes conectados
        return len(self._subs)

    def subscribe(self) -> Subscription:
        sub = Subscription()
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.discard(sub)

    def close_all(self) -> None:
        """Cierra todas las conexiones en vivo (apagado ordenado)."""
        for sub in list(self._subs):
            self._subs.discard(sub)
            sub.evict()

    def _publish(self, event: str, data: object) -> None:
        if not self._subs:
            return
        msg = frame(event, data)
        for sub in list(self._subs):
            try:
                sub.queue.put_nowait(msg)
            except asyncio.QueueFull:
                self._subs.discard(sub)
                sub.evict()
                self.evictions += 1
                log.warning("cliente web demasiado lento: se le desconecta (reconectará solo)")

    # --- entradas desde el Hub -------------------------------------------------------------
    def on_sample(self, s: Sample) -> None:
        d = sample_dict(s)
        self.latest[(s.device, s.variable)] = d
        self._publish("sample", d)

    def on_device(self, device: str, state: str, ts_iso: str, detail: str = "") -> None:
        self._publish("device", {"device": device, "state": state, "ts": ts_iso, "detail": detail})

    def on_transition(self, t: AlarmTransition) -> None:
        self._publish("alarm", {
            "ts": t.ts.isoformat(), "kind": t.kind, "device": t.device, "variable": t.variable,
            "rule": t.rule, "severity": t.severity, "value": t.value, "detail": t.detail,
        })

    def on_process(self, e: ProcessEvent) -> None:
        self._publish("process", {
            "ts": e.ts.isoformat(), "device": e.device, "variable": e.variable,
            "old": e.old_value, "new": e.new_value, "detail": e.detail,
        })
