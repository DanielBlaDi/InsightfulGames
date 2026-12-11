import asyncio

import httpx
import pytest

from orchestration import breaker, upstream
from orchestration.breaker import CLOSED, HALF_OPEN, OPEN, CircuitBreaker
from orchestration.errors import CircuitOpen, UpstreamTimeout, UpstreamUnreachable

BASE = "http://svc:1"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_breaker(clock, threshold=5, open_seconds=10):
    return CircuitBreaker("svc", failure_threshold=threshold, open_seconds=open_seconds, clock=clock)


# --------------------------- máquina de estados --------------------------- #


def test_opens_after_threshold_consecutive_failures():
    cb = make_breaker(FakeClock())
    for _ in range(4):
        assert cb.allow()
        cb.record_failure()
    assert cb.state == CLOSED
    assert cb.allow()
    cb.record_failure()
    assert cb.state == OPEN
    assert not cb.allow()


def test_success_resets_failure_count():
    cb = make_breaker(FakeClock())
    for _ in range(4):
        cb.allow()
        cb.record_failure()
    cb.allow()
    cb.record_success()
    for _ in range(4):
        cb.allow()
        cb.record_failure()
    assert cb.state == CLOSED


def test_half_open_allows_single_trial_then_closes_on_success():
    clock = FakeClock()
    cb = make_breaker(clock)
    for _ in range(5):
        cb.allow()
        cb.record_failure()
    clock.advance(9.9)
    assert not cb.allow()
    clock.advance(0.2)
    assert cb.allow()  # llamada de prueba
    assert cb.state == HALF_OPEN
    assert not cb.allow()  # solo una a la vez
    cb.record_success()
    assert cb.state == CLOSED
    assert cb.allow()


def test_half_open_failure_reopens_for_another_period():
    clock = FakeClock()
    cb = make_breaker(clock)
    for _ in range(5):
        cb.allow()
        cb.record_failure()
    clock.advance(10)
    assert cb.allow()
    cb.record_failure()
    assert cb.state == OPEN
    assert cb.retry_after() == pytest.approx(10)
    clock.advance(5)
    assert not cb.allow()


def test_abandoned_trial_frees_the_slot():
    clock = FakeClock()
    cb = make_breaker(clock)
    for _ in range(5):
        cb.allow()
        cb.record_failure()
    clock.advance(10)
    assert cb.allow()
    cb.record_abandoned()
    assert cb.allow()


def test_threshold_zero_disables_breaker():
    cb = make_breaker(FakeClock(), threshold=0)
    for _ in range(50):
        assert cb.allow()
        cb.record_failure()
    assert cb.state == CLOSED


def test_registry_reads_env(monkeypatch):
    monkeypatch.setenv("CB_FAILURE_THRESHOLD", "3")
    monkeypatch.setenv("CB_OPEN_SECONDS", "2.5")
    reg = breaker.BreakerRegistry()
    assert (reg.failure_threshold, reg.open_seconds) == (3, 2.5)
    assert reg.get("a") is reg.get("a")
    assert reg.get("a") is not reg.get("b")


def test_registry_ignores_invalid_env(monkeypatch):
    monkeypatch.setenv("CB_FAILURE_THRESHOLD", "x")
    monkeypatch.setenv("CB_OPEN_SECONDS", "y")
    reg = breaker.BreakerRegistry()
    assert (reg.failure_threshold, reg.open_seconds) == (5, 10.0)


# ------------------------- integración upstream.call ------------------------ #


def run(coro):
    return asyncio.run(coro)


def counting_handler(response_or_exc):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if isinstance(response_or_exc, Exception):
            raise response_or_exc
        return response_or_exc

    return handler, calls


def call_n(handler, n, service="profile"):
    async def go():
        results = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            for _ in range(n):
                try:
                    results.append(await upstream.call(c, BASE, service, "GET", "/x", timeout=1))
                except Exception as exc:  # noqa: BLE001
                    results.append(exc)
        return results

    return run(go())


@pytest.mark.parametrize(
    "failure, expected",
    [(httpx.ReadTimeout("t"), UpstreamTimeout), (httpx.ConnectError("c"), UpstreamUnreachable)],
)
def test_open_circuit_skips_network_and_returns_503(failure, expected):
    clock = FakeClock()
    breaker.configure(failure_threshold=5, open_seconds=10, clock=clock)
    handler, calls = counting_handler(failure)

    results = call_n(handler, 8)

    assert calls["n"] == 5  # tras 5 fallos ya no se llama al servicio
    assert all(type(r) is expected for r in results[:5])
    assert all(isinstance(r, CircuitOpen) for r in results[5:])
    assert all((r.status, r.code) == (503, "SERVICES_UNAVAILABLE") for r in results)


def test_5xx_responses_count_as_failures():
    breaker.configure(failure_threshold=3, open_seconds=10, clock=FakeClock())
    handler, calls = counting_handler(httpx.Response(500, text="boom"))
    results = call_n(handler, 5)
    assert calls["n"] == 3
    assert isinstance(results[-1], CircuitOpen)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, json={"error": {"code": "ENGINE_BUSY", "message": "m"}}),
        httpx.Response(504, json={"error": {"code": "ENGINE_TIMEOUT", "message": "m"}}),
        httpx.Response(404, json={"error": {"code": "GAME_NOT_FOUND", "message": "m"}}),
        httpx.Response(409, json={"error": {"code": "VERSION_CONFLICT", "message": "m"}}),
    ],
)
def test_busy_and_4xx_do_not_open(response):
    breaker.configure(failure_threshold=2, open_seconds=10, clock=FakeClock())
    handler, calls = counting_handler(response)
    call_n(handler, 6)
    assert calls["n"] == 6
    assert breaker.registry().get("profile").state == CLOSED


def test_open_circuit_does_not_affect_other_services():
    breaker.configure(failure_threshold=2, open_seconds=10, clock=FakeClock())

    def handler(req):
        if "/internal/profile/" in str(req.url):
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={})

    call_n(handler, 3, service="profile")
    ok = call_n(handler, 3, service="logic")
    assert breaker.registry().states() == {"profile": OPEN, "logic": CLOSED}
    assert all(r.status_code == 200 for r in ok)


def test_recovers_after_open_period():
    clock = FakeClock()
    breaker.configure(failure_threshold=2, open_seconds=10, clock=clock)
    state = {"down": True}

    def handler(req):
        if state["down"]:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={})

    call_n(handler, 3)
    assert breaker.registry().get("profile").state == OPEN
    state["down"] = False
    assert isinstance(call_n(handler, 1)[0], CircuitOpen)
    clock.advance(10)
    assert call_n(handler, 1)[0].status_code == 200
    assert breaker.registry().get("profile").state == CLOSED
