import asyncio

import httpx

from monitor import discover_healthy_instances


def test_discovery_only_returns_healthy_dns_instances():
    addresses = {"10.20.3.31", "10.20.3.32", "10.20.3.33"}

    def handler(request):
        if request.url.host == "10.20.3.32":
            return httpx.Response(503)
        if request.url.host == "10.20.3.33":
            return httpx.Response(200, json=["invalid", "health"])
        return httpx.Response(200, json={"status": "ok"})

    async def run_check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await discover_healthy_instances(client, lambda: addresses)

    instances = asyncio.run(run_check())

    assert instances == ["http://10.20.3.31:8082"]


def test_discovery_returns_empty_when_dns_has_no_instances():
    async def run_check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
            return await discover_healthy_instances(client, lambda: set())

    assert asyncio.run(run_check()) == []


def test_discovery_tracks_instance_appearance_and_removal():
    addresses = {"10.20.3.31"}

    async def run_check():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"status": "ok"})
            )
        ) as client:
            first = await discover_healthy_instances(client, lambda: set(addresses))
            addresses.add("10.20.3.32")
            second = await discover_healthy_instances(client, lambda: set(addresses))
            addresses.remove("10.20.3.31")
            third = await discover_healthy_instances(client, lambda: set(addresses))
            return first, second, third

    first, second, third = asyncio.run(run_check())

    assert first == ["http://10.20.3.31:8082"]
    assert second == ["http://10.20.3.31:8082", "http://10.20.3.32:8082"]
    assert third == ["http://10.20.3.32:8082"]