"""Llamada HTTP a un servicio, independiente del Request de FastAPI."""

import logging
import os
import random
import time
from typing import Any

import httpx

from .errors import UpstreamTimeout, UpstreamUnreachable

logger = logging.getLogger("gateway.orchestration")

DISCOVERY_CACHE_SECONDS = float(os.getenv("DISCOVERY_CACHE_SECONDS", "2"))
_discovery_cache: tuple[float, list[str]] | None = None


async def discover_logic_url(client: httpx.AsyncClient, fallback: str) -> str:
    """Resolve one healthy Game Logic replica from the discovery monitor."""
    global _discovery_cache

    discovery_url = os.getenv(
        "SERVICE_DISCOVERY_URL",
        "",
    ).rstrip("/")

    if not discovery_url:
        return fallback.rstrip("/")

    now = time.monotonic()
    if _discovery_cache is not None:
        cached_at, instances = _discovery_cache
        if now - cached_at < DISCOVERY_CACHE_SECONDS and instances:
            return random.choice(instances)

    try:
        response = await client.get(
            f"{discovery_url}/v1/services/game-logic/instances",
            timeout=1.5,
        )
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        raise UpstreamUnreachable()

    if response.status_code != 200 or not isinstance(payload, dict):
        raise UpstreamUnreachable()

    instances = payload.get("instances")
    if not isinstance(instances, list):
        raise UpstreamUnreachable()

    valid_instances = [
        instance.rstrip("/")
        for instance in instances
        if isinstance(instance, str)
        and instance.startswith("http://")
    ]
    if not valid_instances:
        raise UpstreamUnreachable()

    _discovery_cache = (now, valid_instances)
    return random.choice(valid_instances)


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
    """
    out_headers = {"Accept": "application/json", **(headers or {})}
    if user_id:
        out_headers["X-User-Id"] = user_id

    kwargs: dict[str, Any] = {"headers": out_headers, "params": params, "timeout": timeout}
    if json is not None:
        kwargs["json"] = json
    elif content is not None:
        kwargs["content"] = content

    if service == "logic":
        base_url = await discover_logic_url(client, base_url)

    url = f"{base_url}/internal/{service}{path}"

    try:
        response = await client.request(method, url, **kwargs)
    except httpx.TimeoutException:
        logger.error("Timeout: %s %s/%s", method, service, path)
        raise UpstreamTimeout()
    except httpx.RequestError:
        logger.error("Servicio inalcanzable: %s %s/%s", method, service, path)
        raise UpstreamUnreachable()

    logger.info("%s %s%s -> %s", method, service, path, response.status_code)
    return response
