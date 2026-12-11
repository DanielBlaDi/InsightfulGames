"""Circuit Breaker por servicio destino (P4, Fiabilidad 4).

Cada proceso de gateway guarda un interruptor por servicio (auth, logic, profile, ...):

- closed:    las llamadas pasan; se cuentan los fallos seguidos (un éxito reinicia la cuenta).
- open:      tras CB_FAILURE_THRESHOLD fallos seguidos, se responde 503 al instante sin llamar
             al servicio durante CB_OPEN_SECONDS.
- half_open: pasado ese tiempo se deja pasar UNA llamada de prueba; si sale bien se cierra,
             si falla se vuelve a abrir. Mientras la prueba está en curso, el resto recibe 503.

CB_FAILURE_THRESHOLD=0 desactiva el Circuit Breaker (sirve como línea base en las mediciones).
Todo corre en un solo event loop por proceso, así que no hace falta lock.
"""

import logging
import os
import time
from typing import Callable

logger = logging.getLogger("gateway.breaker")

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, str(default))))
    except ValueError:
        return default


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int,
        open_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.open_seconds = open_seconds
        self._clock = clock
        self._state = CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._trial_in_flight = False

    @property
    def enabled(self) -> bool:
        return self.failure_threshold > 0

    @property
    def state(self) -> str:
        return self._state

    def retry_after(self) -> float:
        """Segundos que faltan para la próxima llamada de prueba (0 si no está abierto)."""
        if self._state != OPEN:
            return 0.0
        return max(0.0, self.open_seconds - (self._clock() - self._opened_at))

    def allow(self) -> bool:
        """¿Puede salir esta llamada? Si devuelve True, el llamador DEBE informar el desenlace
        con record_success, record_failure o record_abandoned."""
        if not self.enabled:
            return True
        if self._state == OPEN:
            if self._clock() - self._opened_at < self.open_seconds:
                return False
            self._move(HALF_OPEN)
        if self._state == HALF_OPEN:
            if self._trial_in_flight:
                return False
            self._trial_in_flight = True
        return True

    def record_success(self) -> None:
        if not self.enabled:
            return
        self._failures = 0
        self._trial_in_flight = False
        if self._state != CLOSED:
            self._move(CLOSED)

    def record_failure(self) -> None:
        if not self.enabled:
            return
        self._trial_in_flight = False
        if self._state == HALF_OPEN:
            self._open()
            return
        self._failures += 1
        if self._state == CLOSED and self._failures >= self.failure_threshold:
            self._open()

    def record_abandoned(self) -> None:
        """La llamada se canceló sin desenlace (p. ej. el cliente se fue): libera la prueba."""
        self._trial_in_flight = False

    def _open(self) -> None:
        self._opened_at = self._clock()
        self._move(OPEN)

    def _move(self, new_state: str) -> None:
        old, self._state = self._state, new_state
        log = logger.warning if new_state == OPEN else logger.info
        log("circuito %s: %s -> %s", self.name, old, new_state)


class BreakerRegistry:
    """Un CircuitBreaker por servicio, creado al primer uso."""

    def __init__(
        self,
        *,
        failure_threshold: int | None = None,
        open_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = (
            _env_int("CB_FAILURE_THRESHOLD", 5) if failure_threshold is None else failure_threshold
        )
        self.open_seconds = (
            _env_float("CB_OPEN_SECONDS", 10.0) if open_seconds is None else open_seconds
        )
        self._clock = clock
        self._breakers: dict[str, CircuitBreaker] = {}

    def get(self, service: str) -> CircuitBreaker:
        breaker = self._breakers.get(service)
        if breaker is None:
            breaker = CircuitBreaker(
                service,
                failure_threshold=self.failure_threshold,
                open_seconds=self.open_seconds,
                clock=self._clock,
            )
            self._breakers[service] = breaker
        return breaker

    def states(self) -> dict[str, str]:
        return {name: b.state for name, b in self._breakers.items()}


# Registro del proceso. Las pruebas pueden reemplazarlo con configure().
breakers = BreakerRegistry()


def configure(**kwargs) -> BreakerRegistry:
    """Reemplaza el registro global (pruebas o reconfiguración)."""
    global breakers
    breakers = BreakerRegistry(**kwargs)
    return breakers


def registry() -> BreakerRegistry:
    return breakers


# Códigos 5xx del contrato que indican un servicio vivo pero ocupado: no abren el circuito.
NON_FAILURE_CODES = frozenset({"ENGINE_BUSY", "ENGINE_TIMEOUT"})
FAILURE_STATUSES = frozenset({500, 502, 503, 504})


def is_failure_response(status: int, error_code: str | None) -> bool:
    return status in FAILURE_STATUSES and error_code not in NON_FAILURE_CODES
