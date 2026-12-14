from collections import Counter

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from main import JWT_ALGORITHM, JWT_SECRET, app
from orchestration import breaker
from test_pgn import SCHOLAR, game_state
from test_single_player_flows import A, B, World, token
from test_tutor_flows import ANALYSIS, G1, POST, Services, game


@pytest.fixture
def stub_security_quota():
    """Usa el conector real, con Auth simulado en el transporte."""


@pytest.fixture
def env():
    counts = Counter()
    logic = World()
    tutor = Services()
    tutor.games[G1] = game(users=(A, B))
    tutor.tutor[POST] = (202, ANALYSIS)
    calls = []

    async def route(req):
        path = req.url.path
        calls.append(path)
        if path.startswith("/internal/auth/quota/"):
            assert "X-User-Id" not in req.headers
            claims = jwt.decode(req.headers["Authorization"][7:], JWT_SECRET, algorithms=[JWT_ALGORITHM])
            bucket = (claims["sub"], path)
            if counts[bucket] >= 5:
                return httpx.Response(429, headers={"Retry-After": "60"},
                                      json={"error": {"code": "RATE_LIMIT_EXCEEDED", "message": "test"}})
            counts[bucket] += 1
            return httpx.Response(204)
        if path == "/internal/logic/games/import":
            return httpx.Response(201, json=game_state(mode="imported"))
        if path.endswith(G1) or path == POST[1]:
            return tutor.handler(req)
        return await logic.handler(req)

    with TestClient(app) as client:
        app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(route))
        client.cookies.set("session", token(A))
        yield client, calls, counts


def test_web_counts_each_operation_before_game_logic_or_tutor(env):
    client, calls, counts = env
    for path, body, code in (("/games", {"mode": "local"}, 201), ("/tutor/analyses", {"gameId": G1}, 202),
                             ("/games/import", {"pgn": SCHOLAR}, 201)):
        for _ in range(5):
            assert client.post(path, json=body).status_code == code
        calls.clear()
        denied = client.post(path, json=body, headers={"X-User-Id": B, "Authorization": f"Bearer {token(B)}"})
        assert denied.status_code == 429 and denied.headers["Retry-After"] == "60"
        assert denied.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert len(calls) == 1 and calls[0].startswith("/internal/auth/quota/")

    assert sorted(counts.values()) == [5, 5, 5]
    client.cookies.set("session", token(B))
    assert client.post("/games", json={"mode": "local"}).status_code == 201


def test_missing_session_never_contacts_quota_or_downstream(env):
    client, calls, _ = env
    client.cookies.clear()
    assert client.post("/games", json={"mode": "local"}).status_code == 401
    assert client.post("/internal/auth/quota/create-game").status_code == 404
    assert calls == []


@pytest.mark.parametrize("fault", [503, 429, httpx.ConnectError("simulated")])
def test_unavailable_quota_fails_closed_without_opening_auth_login(monkeypatch, fault):
    monkeypatch.setattr(breaker, "registry", breaker.BreakerRegistry(1))
    calls = []

    def route(req):
        calls.append(req.url.path)
        if req.url.path == "/internal/auth/quota/create-game":
            if isinstance(fault, Exception):
                raise fault
            return httpx.Response(fault)
        if req.url.path == "/internal/auth/login":
            return httpx.Response(200, json={"accessToken": token(A), "expiresIn": 60, "user": {"userId": A}})
        raise AssertionError("No debe realizar trabajo de dominio")

    with TestClient(app) as client:
        app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(route))
        client.cookies.set("session", token(A))
        assert client.post("/games", json={"mode": "local"}).status_code == 503
        assert client.post("/auth/login", json={"username": "ana", "password": "test"}).status_code == 200
    assert calls == ["/internal/auth/quota/create-game", "/internal/auth/login"]
