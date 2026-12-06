"""Health-aware discovery for Game Logic instances on the Compose network."""

import asyncio
import logging
import os
import socket
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

SERVICE_HOST = os.getenv("GAME_LOGIC_HOST", "game-logic-component")
SERVICE_PORT = int(os.getenv("GAME_LOGIC_PORT", "8082"))
POLL_INTERVAL = float(os.getenv("DISCOVERY_POLL_INTERVAL", "2"))
PROBE_TIMEOUT = float(os.getenv("DISCOVERY_PROBE_TIMEOUT", "1.5"))

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
logger = logging.getLogger("service-discovery.monitor")


def resolve_addresses() -> set[str]:
    records = socket.getaddrinfo(
        SERVICE_HOST,
        SERVICE_PORT,
        family=socket.AF_INET,
        type=socket.SOCK_STREAM,
    )
    return {record[4][0] for record in records}


async def probe_instance(client: httpx.AsyncClient, address: str) -> str | None:
    try:
        response = await client.get(
            f"http://{address}:{SERVICE_PORT}/health",
            headers={"Host": SERVICE_HOST},
            timeout=PROBE_TIMEOUT,
        )
        body = response.json()
        if response.status_code == 200 and isinstance(body, dict) and body.get("status") == "ok":
            return f"http://{address}:{SERVICE_PORT}"
    except (httpx.HTTPError, ValueError):
        pass
    return None


async def discover_healthy_instances(
    client: httpx.AsyncClient,
    address_resolver=resolve_addresses,
) -> list[str]:
    try:
        addresses = await asyncio.to_thread(address_resolver)
    except OSError as exc:
        logger.warning("No se pudo resolver %s: %s", SERVICE_HOST, exc)
        return []

    results = await asyncio.gather(
        *(probe_instance(client, address) for address in sorted(addresses))
    )
    return [endpoint for endpoint in results if endpoint is not None]


async def monitor_loop(app: FastAPI) -> None:
    async with httpx.AsyncClient() as client:
        while True:
            instances = await discover_healthy_instances(client)
            app.state.instances = instances
            logger.info("Instancias saludables de Game Logic: %s", len(instances))
            await asyncio.sleep(POLL_INTERVAL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.instances = []
    task = asyncio.create_task(monitor_loop(app))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


app = FastAPI(title="InsightfulGames Service Discovery Monitor", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/v1/services/game-logic/instances")
async def game_logic_instances():
    return {"service": "game-logic", "instances": app.state.instances}