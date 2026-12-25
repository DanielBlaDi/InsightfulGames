"""Ciclo de recuperación y aislamiento de los circuitos HTTP."""

import asyncio

import httpx
import pytest

from orchestration import breaker, upstream
from orchestration.errors import CircuitOpen, UpstreamTimeout, UpstreamUnreachable


@pytest.fixture
def circuits(monkeypatch):
    now = [0.0]
    registry = breaker.BreakerRegistry(2, 10, lambda: now[0])
    monkeypatch.setattr(breaker, "registry", registry)
    return registry, now


def test_late_results_cannot_override_current_state(circuits):
    registry, now = circuits
    circuit = registry.get("logic")
    old = circuit.acquire()
    circuit.complete(circuit.acquire(), True)
    circuit.complete(circuit.acquire(), False)
    circuit.complete(circuit.acquire(), True)
    assert circuit.state == breaker.CLOSED
    circuit.complete(circuit.acquire(), True)
    circuit.complete(old, False)
    assert circuit.state == breaker.OPEN and circuit.acquire() is None
    now[0] = 10
    probe = circuit.acquire()
    assert circuit.state == breaker.HALF_OPEN and circuit.acquire() is None
    circuit.complete(old, True)
    circuit.complete(old, None)
    assert circuit.acquire() is None
    circuit.complete(probe, True)
    assert circuit.state == breaker.OPEN and circuit.acquire() is None
    now[0] = 20
    probe = circuit.acquire()
    circuit.complete(probe, None)
    next_probe = circuit.acquire()
    assert next_probe != probe
    circuit.complete(next_probe, False)
    assert circuit.state == breaker.CLOSED


def test_process_and_service_state_are_independent(circuits):
    registry, _ = circuits
    logic = registry.get("logic")
    for _ in range(2):
        logic.complete(logic.acquire(), True)
    assert logic.state == breaker.OPEN
    assert registry.get("profile").state == breaker.CLOSED
    assert breaker.BreakerRegistry(2).get("logic").state == breaker.CLOSED
    disabled = breaker.BreakerRegistry().get("logic")
    for _ in range(10):
        disabled.complete(disabled.acquire(), True)
    assert disabled.state == breaker.CLOSED


@pytest.mark.parametrize("outcome", [500, 502, 503, 504, httpx.ConnectError("test"), httpx.ReadTimeout("test")])
def test_http_failures_open_and_recover_without_retry(circuits, outcome):
    _, now = circuits
    seen = []

    async def handle(request):
        seen.append(request.url.path)
        if request.url.path.startswith("/internal/logic/") and now[0] == 0:
            if isinstance(outcome, Exception):
                raise outcome
            return httpx.Response(outcome)
        return httpx.Response(200)

    async def case():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            async def call(service="logic"):
                return await upstream.call(client, "http://service", service, "POST", "/games", timeout=15)

            for _ in range(2):
                if isinstance(outcome, Exception):
                    with pytest.raises((UpstreamTimeout, UpstreamUnreachable)):
                        await call()
                else:
                    assert (await call()).status_code == outcome
            with pytest.raises(CircuitOpen):
                await call()
            assert seen == ["/internal/logic/games"] * 2
            assert (await call("profile")).status_code == 200
            now[0] = 10
            assert (await call()).status_code == 200
            assert (await call()).status_code == 200

    asyncio.run(case())


def test_bounded_by_connection_and_total_timeout_and_pool_is_neutral(circuits):
    registry, _ = circuits
    tested = []

    async def handle(request):
        tested.append(request.extensions["timeout"])
        if len(tested) <= 2:
            raise httpx.PoolTimeout("test")
        await asyncio.sleep(1)
        return httpx.Response(200)

    async def case():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            for timeout in (15, 2, 0.01):
                with pytest.raises(UpstreamTimeout):
                    await upstream.call(client, "http://service", "logic", "GET", "/games", timeout=timeout)

    asyncio.run(case())
    assert [t["connect"] for t in tested] == [3, 2, 0.01]
    assert [t["read"] for t in tested] == [15, 2, 0.01]
    assert registry.get("logic").state == breaker.CLOSED
    assert registry.get("logic").failures == 1


@pytest.mark.parametrize("service,status,code", [
    ("logic", 429, "TOO_MANY_REQUESTS"),
    ("logic", 409, "VERSION_CONFLICT"),
    ("engine", 503, "ENGINE_BUSY"),
    ("engine", 504, "ENGINE_TIMEOUT"),
])
def test_capacity_and_domain_responses_do_not_open(circuits, service, status, code):
    registry, _ = circuits
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json={"error": {"code": code, "message": "test"}}))

    async def case():
        async with httpx.AsyncClient(transport=transport) as client:
            for _ in range(3):
                assert (await upstream.call(client, "http://service", service, "GET", "/games", timeout=1)).status_code == status

    asyncio.run(case())
    assert registry.get(service).state == breaker.CLOSED
