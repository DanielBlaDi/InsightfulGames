"""Llamada HTTP a un servicio, independiente del Request de FastAPI."""

import asyncio
import logging
import math
import os
from typing import Any

import httpx

from . import breaker
from .errors import CircuitOpen, UpstreamTimeout, UpstreamUnreachable, is_contract_error, payload_of

logger = logging.getLogger("gateway.orchestration")
CONNECT_TIMEOUT = float(os.getenv("HTTP_CONNECT_TIMEOUT", "3"))
if not math.isfinite(CONNECT_TIMEOUT) or CONNECT_TIMEOUT < 0:
    raise ValueError("HTTP_CONNECT_TIMEOUT debe ser finito y >= 0")


async def call(
    client: httpx.AsyncClient,
    base_url: str,
    service: str,
    method: str,
    path: str,
    *,
    user_id: str | None = None,
    params: Any = None,
    content: bytes | None = None,
    json: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float,
    circuit_key: str | None = None,
) -> httpx.Response:
    """Llama a {base_url}/internal/{service}{path}.

    X-User-Id solo se envía si se pasa user_id. Los timeouts y fallos de conexión
    se convierten en UpstreamTimeout / UpstreamUnreachable (503 SERVICES_UNAVAILABLE).
    Las respuestas de error del servicio se devuelven sin traducir.
    """
    url = f"{base_url}/internal/{service}{path}"
    out_headers = {"Accept": "application/json", **(headers or {})}
    if user_id:
        out_headers["X-User-Id"] = user_id

    connect = min(CONNECT_TIMEOUT, timeout) if CONNECT_TIMEOUT else timeout
    kwargs: dict[str, Any] = {"headers": out_headers, "params": params, "timeout": httpx.Timeout(timeout, connect=connect)}
    if json is not None:
        kwargs["json"] = json
    elif content is not None:
        kwargs["content"] = content

    circuit = breaker.registry.get(circuit_key or service)
    permit = circuit.acquire()
    if permit is None:
        logger.info("circuito abierto para %s", circuit.name)
        raise CircuitOpen()

    failed = None
    try:
        response = await asyncio.wait_for(client.request(method, url, **kwargs), timeout=timeout)
        failed = response.status_code in breaker.FAILURE_STATUSES
        if failed and service == "engine":
            payload = payload_of(response)
            if is_contract_error(payload):
                failed = payload["error"]["code"] not in breaker.NON_FAILURE_CODES
    except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
        # Agotar el pool propio no es evidencia de que el servicio destino haya fallado.
        failed = None if isinstance(exc, httpx.PoolTimeout) else True
        logger.error("Timeout: %s %s/%s", method, service, path)
        raise UpstreamTimeout() from exc
    except httpx.RequestError as exc:
        failed = True
        logger.error("Servicio inalcanzable: %s %s/%s", method, service, path)
        raise UpstreamUnreachable() from exc
    finally:
        circuit.complete(permit, failed)

    logger.info("%s %s%s -> %s", method, service, path, response.status_code)
    return response
