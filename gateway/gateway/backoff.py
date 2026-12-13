"""Espera exponencial con jitter para reintentar conexiones."""

from __future__ import annotations

import random


class Backoff:
    """1 s, 2 s, 4 s … hasta ``maximum``, con ±``jitter`` de variación.

    El jitter evita que varias fuentes caídas a la vez reintenten sincronizadas.
    ``reset()`` se llama tras una conexión lograda.
    """

    def __init__(
        self,
        initial: float = 1.0,
        maximum: float = 15.0,
        factor: float = 2.0,
        jitter: float = 0.2,
        rng: random.Random | None = None,
    ) -> None:
        if initial <= 0 or maximum < initial or factor < 1 or not 0 <= jitter < 1:
            raise ValueError("parámetros de backoff inválidos")
        self._initial, self._maximum, self._factor, self._jitter = initial, maximum, factor, jitter
        self._rng = rng or random.Random()
        self._attempt = 0

    def next_delay(self) -> float:
        base = min(self._maximum, self._initial * self._factor**self._attempt)
        self._attempt += 1
        if self._jitter:
            base *= 1.0 + self._rng.uniform(-self._jitter, self._jitter)
        return base

    def reset(self) -> None:
        self._attempt = 0
