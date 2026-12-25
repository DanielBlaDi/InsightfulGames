"""Circuitos locales por destino lógico, compartidos por los flujos HTTP de cada gateway."""

import logging
import math
import os
import time
from typing import Callable


logger = logging.getLogger("gateway.breaker")
CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"
FAILURE_STATUSES = frozenset({500, 502, 503, 504})
NON_FAILURE_CODES = frozenset({"ENGINE_BUSY", "ENGINE_TIMEOUT"})


class CircuitBreaker:
    def __init__(self, name: str, threshold: int, open_seconds: float, clock: Callable[[], float]):
        self.name = name
        self.threshold = threshold
        self.open_seconds = open_seconds
        self.clock = clock
        self.state = CLOSED
        self.failures = 0
        self.until = 0.0
        self.generation = 0
        self.probing = False

    def acquire(self) -> int | None:
        """Admite sin esperar. El turno identifica la generación que debe recibir el resultado."""
        if self.state == OPEN:
            if self.clock() < self.until:
                return None
            self._transition(HALF_OPEN)
        if self.state == HALF_OPEN:
            if self.probing:
                return None
            self.probing = True
            self.generation += 1
        return self.generation

    def complete(self, permit: int, failed: bool | None) -> None:
        # Una llamada que salió antes de abrir el circuito no puede decidir una recuperación posterior.
        if self.threshold == 0 or permit != self.generation:
            return
        if self.state == HALF_OPEN:
            self.probing = False
            if failed is not None:
                self._transition(OPEN if failed else CLOSED)
            return
        if failed is True:
            self.failures += 1
            if self.failures >= self.threshold:
                self._transition(OPEN)
        elif failed is False:
            self.failures = 0

    def _transition(self, state: str) -> None:
        previous = self.state
        self.state = state
        self.generation += 1
        if state == OPEN:
            self.until = self.clock() + self.open_seconds
        elif state == CLOSED:
            self.failures = 0
        logger.info("circuito %s: %s -> %s", self.name, previous, state)


class BreakerRegistry:
    def __init__(self, threshold: int = 0, open_seconds: float = 10, clock: Callable[[], float] = time.monotonic):
        if threshold < 0 or not math.isfinite(open_seconds) or open_seconds <= 0:
            raise ValueError("CB_FAILURE_THRESHOLD debe ser >= 0 y CB_OPEN_SECONDS debe ser finito y > 0")
        self.threshold = threshold
        self.open_seconds = open_seconds
        self.clock = clock
        self.circuits: dict[str, CircuitBreaker] = {}

    def get(self, service: str) -> CircuitBreaker:
        if service not in self.circuits:
            self.circuits[service] = CircuitBreaker(service, self.threshold, self.open_seconds, self.clock)
        return self.circuits[service]


registry = BreakerRegistry(
    threshold=int(os.getenv("CB_FAILURE_THRESHOLD", "0")),
    open_seconds=float(os.getenv("CB_OPEN_SECONDS", "10")),
)
