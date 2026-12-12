"""Llamada HTTP a un servicio, independiente del Request de FastAPI."""

import logging
import os
from typing import Any

import httpx

from . import breaker
from .errors import CircuitOpen, UpstreamTimeout, UpstreamUnreachable, is_contract_error, payload_of

logger = logging.getLogger("gateway.orchestration")

# Tiempo máximo para abrir la conexión con un servicio, aparte del timeout total de la petición.
# En un clúster sobre VPN, un nodo apagado no rechaza la conexión: los paquetes se pierden y el
# intento esperaría el timeout completo. Con un límite corto el fallo se detecta antes (y el
# Circuit Breaker lo cuenta antes). 0 o negativo = sin límite aparte (se usa el total).
CONNECT_TIMEOUT = float(os.getenv("HTTP_CONNECT_TIMEOUT", "3"))


def timeouts(total: float, connect: float | None = None) -> httpx.Timeout:
    """Timeout de httpx: `total` para leer/escribir y un límite más corto para conectar."""
    limit = CONNECT_TIMEOUT if connect is None else connect
    return httpx.Timeout(total, connect=limit if 0 < limit < total else total)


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
) -> httpx.Response:
    """Llama a {base_url}/internal/{service}{path}.

    X-User-Id solo se envía si se pasa user_id. Los timeouts y fallos de conexión
    se convierten en UpstreamTimeout / UpstreamUnreachable (503 SERVICES_UNAVAILABLE).
    Las respuestas de error del servicio se devuelven sin traducir.

    Circuit Breaker: si el circuito del servicio está abierto se lanza CircuitOpen (503) sin
    llamar al servicio. Timeouts, fallos de conexión y 5xx (salvo ENGINE_BUSY/ENGINE_TIMEOUT)
    cuentan como fallo; cualquier otra respuesta cuenta como éxito.
    """
    cb = breaker.registry().get(service)
    if not cb.allow():
        logger.warning("Circuito abierto, no se llama: %s %s%s", method, service, path)
        raise CircuitOpen(service)

    url = f"{base_url}/internal/{service}{path}"
    out_headers = {"Accept": "application/json", **(headers or {})}
    if user_id:
        out_headers["X-User-Id"] = user_id

    kwargs: dict[str, Any] = {"headers": out_headers, "params": params, "timeout": timeouts(timeout)}
    if json is not None:
        kwargs["json"] = json
    elif content is not None:
        kwargs["content"] = content

    try:
        response = await client.request(method, url, **kwargs)
    except httpx.TimeoutException:
        cb.record_failure()
        logger.error("Timeout: %s %s%s", method, service, path)
        raise UpstreamTimeout()
    except httpx.RequestError:
        cb.record_failure()
        logger.error("Servicio inalcanzable: %s %s%s", method, service, path)
        raise UpstreamUnreachable()
    except BaseException:
        cb.record_abandoned()  # cancelada u otro error ajeno al servicio
        raise

    if breaker.is_failure_response(response.status_code, _error_code(response)):
        cb.record_failure()
    else:
        cb.record_success()

    logger.info("%s %s%s -> %s", method, service, path, response.status_code)
    return response


def _error_code(response: httpx.Response) -> str | None:
    if response.status_code < 500:
        return None
    payload = payload_of(response)
    return payload["error"]["code"] if is_contract_error(payload) else None
