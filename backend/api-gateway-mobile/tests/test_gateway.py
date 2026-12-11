"""Pruebas del gateway móvil contra el contrato técnico definitivo (secciones 4.11, 4.12 y 5).
Los servicios (Auth, Profile/Stats, Game Logic) se simulan con httpx.MockTransport."""

import os
import sys
import time

os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-123"
os.environ["JWT_ALGORITHM"] = "HS256"
os.environ["HTTP_TIMEOUT"] = "2"

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

import main

USER = "11111111-1111-4111-8111-111111111111"
OTHER = "99999999-9999-4999-8999-999999999999"
GAME = "22222222-2222-4222-8222-222222222222"
MATCH = "33333333-3333-4333-8333-333333333333"


def state(game_id=GAME, mode="vs_bot", participants=None, visibility="private", **extra):
    """GameState como lo entrega Game Logic (solo los campos que usa el gateway)."""
    return {
        "gameId": game_id, "mode": mode, "visibility": visibility,
        "participants": participants if participants is not None else [{"userId": USER, "color": "white"}],
        **extra,
    }


def token(sub=USER, exp_in=3600, secret=None, alg="HS256"):
    claims = {"sub": sub, "username": "ana", "exp": int(time.time()) + exp_in}
    return jwt.encode(claims, secret or main.JWT_SECRET, algorithm=alg)


def auth(**kw):
    return {"Authorization": f"Bearer {token(**kw)}"}


class Internal:
    """Servicios falsos: registran las peticiones y responden según un mapa (método, ruta)."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], object] = {}

    def on(self, method, path, status=200, json=None, exc=None):
        self.routes[(method, path)] = (status, json, exc)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        entry = self.routes.get((request.method, request.url.path))
        if entry is None:
            return httpx.Response(500, json={"oops": "ruta no simulada"})
        status, body, exc = entry
        if exc:
            raise exc
        if body is None:
            return httpx.Response(status)
        return httpx.Response(status, json=body)


@pytest.fixture()
def env():
    internal = Internal()
    with TestClient(main.app) as client:
        main.app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(internal.handler))
        yield client, internal


# ---------------------------------------------------------------- seguridad


def test_health(env):
    client, _ = env
    assert client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/internal/auth/login", "/internal/logic/games", "/INTERNAL/x", "/internal"])
def test_internal_routes_are_404(env, path):
    client, internal = env
    r = client.get(path, headers=auth())
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"
    assert internal.calls == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer basura"},
        auth(exp_in=-10),
        auth(secret="otra-clave-otra-clave-otra-clave-123"),
        auth(sub="no-es-uuid"),
        auth(sub="../../etc"),
    ],
)
def test_protected_routes_need_valid_bearer(env, headers):
    client, internal = env
    for path in ["/home", "/profile/me", "/stats/me", "/games", f"/games/{GAME}", f"/matches/{MATCH}"]:
        r = client.get(path, headers=headers)
        assert r.status_code == 401, path
        assert r.json()["error"]["code"] == "UNAUTHORIZED"
    assert internal.calls == []


def test_cookie_is_not_accepted(env):
    client, _ = env
    r = client.get("/profile/me", cookies={"session": token()})
    assert r.status_code == 401


def test_client_x_user_id_is_never_forwarded(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/{GAME}", json=state())
    r = client.get(f"/games/{GAME}", headers={**auth(), "X-User-Id": OTHER})
    assert r.status_code == 200  # la visibilidad la decide el sub del JWT, no la cabecera del cliente
    assert all("x-user-id" not in c.headers for c in internal.calls)

    r = client.get(f"/games/{GAME}", headers={**auth(sub=OTHER), "X-User-Id": USER})
    assert r.status_code == 404


# --------------------------------------------------------------------- auth


def test_login_passthrough_without_cookie(env):
    client, internal = env
    body = {"accessToken": "jwt", "expiresIn": 3600, "user": {"userId": USER, "username": "ana"}}
    internal.on("POST", "/internal/auth/login", json=body)
    r = client.post("/auth/login", json={"username": "ana", "password": "x"})
    assert r.status_code == 200 and r.json() == body
    assert "set-cookie" not in r.headers


def test_login_invalid_credentials_code(env):
    client, internal = env
    internal.on("POST", "/internal/auth/login", status=401, json={"message": "bad"})
    r = client.post("/auth/login", json={"username": "ana", "password": "x"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_register_ok_and_username_taken(env):
    client, internal = env
    internal.on("POST", "/internal/auth/register", status=201, json={"userId": USER, "username": "ana"})
    r = client.post("/auth/register", json={"username": "ana", "password": "12345678"})
    assert r.status_code == 201 and r.json()["userId"] == USER

    internal.on("POST", "/internal/auth/register", status=409, json={"x": 1})
    r = client.post("/auth/register", json={"username": "ana", "password": "12345678"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "USERNAME_TAKEN"


@pytest.mark.parametrize(
    "body",
    [{"username": "an", "password": "12345678"}, {"username": "ana", "password": "corta"}, {"username": "ana"}],
)
def test_register_validation(env, body):
    client, internal = env
    r = client.post("/auth/register", json=body)
    assert r.status_code == 400 and r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert internal.calls == []


# ------------------------------------------------------------ perfil / stats


def test_profile_and_stats_use_userid_from_jwt(env):
    client, internal = env
    internal.on("GET", f"/internal/profile/users/{USER}/profile", json={"userId": USER, "username": "ana"})
    internal.on("GET", f"/internal/profile/users/{USER}/stats", json={"gamesPlayed": 3, "wins": 2, "losses": 1, "draws": 0})
    assert client.get("/profile/me", headers=auth()).json()["username"] == "ana"
    assert client.get("/stats/me", headers=auth()).json()["wins"] == 2


# --------------------------------------------------------------------- games


def test_games_forwards_cursor_and_clamps_limit(env):
    client, internal = env
    internal.on("GET", "/internal/logic/games", json={"items": [], "nextCursor": None})
    r = client.get("/games?limit=500&cursor=abc", headers=auth())
    assert r.status_code == 200
    q = internal.calls[0].url.params
    assert q["userId"] == USER and q["limit"] == "20" and q["cursor"] == "abc"


def test_games_default_limit_and_invalid_limit(env):
    client, internal = env
    internal.on("GET", "/internal/logic/games", json={"items": [], "nextCursor": None})
    client.get("/games", headers=auth())
    assert internal.calls[0].url.params["limit"] == "20"
    assert "cursor" not in internal.calls[0].url.params
    assert client.get("/games?limit=0", headers=auth()).status_code == 400
    assert client.get("/games?limit=abc", headers=auth()).status_code == 400


def test_game_detail_reads_game_logic_directly(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/{GAME}", json=state(mode="vs_bot"))
    r = client.get(f"/games/{GAME}", headers=auth())
    assert r.status_code == 200 and r.json()["mode"] == "vs_bot"
    assert [c.url.path for c in internal.calls] == [f"/internal/logic/games/{GAME}"]


def test_game_detail_visible_only_to_participants_or_shared(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/{GAME}", json=state(mode="local"))
    assert client.get(f"/games/{GAME}", headers=auth()).status_code == 200
    r = client.get(f"/games/{GAME}", headers=auth(sub=OTHER))
    assert r.status_code == 404 and r.json()["error"]["code"] == "GAME_NOT_FOUND"

    internal.on("GET", f"/internal/logic/games/{GAME}", json=state(mode="local", visibility="shared"))
    assert client.get(f"/games/{GAME}", headers=auth(sub=OTHER)).status_code == 200


def test_game_detail_rejects_multiplayer_games(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/{GAME}", json=state(mode="multiplayer", visibility="shared"))
    r = client.get(f"/games/{GAME}", headers=auth())
    assert r.status_code == 404 and r.json()["error"]["code"] == "GAME_NOT_FOUND"


def test_match_detail_reads_game_logic_by_match(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/by-match/{MATCH}", json=state(mode="multiplayer", matchId=MATCH))
    r = client.get(f"/matches/{MATCH}", headers=auth())
    assert r.status_code == 200 and r.json()["matchId"] == MATCH
    assert [c.url.path for c in internal.calls] == [f"/internal/logic/games/by-match/{MATCH}"]
    assert all("x-user-id" not in c.headers for c in internal.calls)


def test_match_detail_visible_only_to_participants_or_shared(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/by-match/{MATCH}", json=state(mode="multiplayer"))
    denied = client.get(f"/matches/{MATCH}", headers=auth(sub=OTHER))
    assert denied.status_code == 404 and denied.json()["error"]["code"] == "MATCH_NOT_FOUND"

    internal.on("GET", f"/internal/logic/games/by-match/{MATCH}", json=state(mode="multiplayer", visibility="shared"))
    assert client.get(f"/matches/{MATCH}", headers=auth(sub=OTHER)).status_code == 200


def test_match_detail_rejects_non_multiplayer_games(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/by-match/{MATCH}", json=state(mode="local"))
    r = client.get(f"/matches/{MATCH}", headers=auth())
    assert r.status_code == 404 and r.json()["error"]["code"] == "MATCH_NOT_FOUND"


def test_not_found_codes_depend_on_origin(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/{GAME}", status=404, json={"detail": "x"})
    internal.on("GET", f"/internal/logic/games/by-match/{MATCH}", status=404,
                json={"error": {"code": "GAME_NOT_FOUND", "message": "x"}})
    assert client.get(f"/games/{GAME}", headers=auth()).json()["error"]["code"] == "GAME_NOT_FOUND"
    # Game Logic dice GAME_NOT_FOUND; para una partida multiplayer el cliente ve MATCH_NOT_FOUND
    assert client.get(f"/matches/{MATCH}", headers=auth()).json()["error"]["code"] == "MATCH_NOT_FOUND"
    internal.on("GET", f"/internal/profile/users/{USER}/profile", status=404, json={"detail": "x"})
    assert client.get("/profile/me", headers=auth()).json()["error"]["code"] == "NOT_FOUND"


def test_contract_errors_pass_through(env):
    client, internal = env
    err = {"error": {"code": "GAME_NOT_FOUND", "message": "Texto del servicio"}}
    internal.on("GET", f"/internal/logic/games/{GAME}", status=404, json=err)
    r = client.get(f"/games/{GAME}", headers=auth())
    assert r.status_code == 404 and r.json() == err


def test_each_service_is_called_directly_on_its_own_host(env):
    client, internal = env
    internal.on("GET", f"/internal/profile/users/{USER}/profile", json={"userId": USER})
    internal.on("GET", f"/internal/logic/games/{GAME}", json=state())
    internal.on("POST", "/internal/auth/login", json={"accessToken": "t"})
    client.get("/profile/me", headers=auth())
    client.get(f"/games/{GAME}", headers=auth())
    client.post("/auth/login", json={"username": "ana", "password": "x"})
    hosts = {c.url.path.split("/")[2]: c.url.host for c in internal.calls}
    assert hosts == {
        "profile": "profile-stats-component",
        "logic": "game-logic-component",
        "auth": "auth-component",
    }


def test_malformed_ids_never_reach_internal(env):
    client, internal = env
    assert client.get("/games/../../auth", headers=auth()).status_code == 404
    r = client.get("/games/no-es-uuid", headers=auth())
    assert r.status_code == 404 and r.json()["error"]["code"] == "GAME_NOT_FOUND"
    r = client.get("/matches/no-es-uuid", headers=auth())
    assert r.status_code == 404 and r.json()["error"]["code"] == "MATCH_NOT_FOUND"
    assert internal.calls == []


def test_tutor_routes_are_not_exposed(env):
    client, _ = env
    assert client.get("/tutor/analyses", headers=auth()).status_code == 404
    assert client.post("/tutor/analyses", headers=auth(), json={}).status_code == 404


# ---------------------------------------------------------------------- home

PROFILE = {"userId": USER, "username": "ana", "createdAt": "2026-10-10T15:00:00Z"}
STATS = {"gamesPlayed": 1, "wins": 1, "losses": 0, "draws": 0}
GAMES = {"items": [{"gameId": GAME, "mode": "local"}], "nextCursor": "c1"}


def home_routes(internal, profile=200, stats=200, games=200):
    internal.on("GET", f"/internal/profile/users/{USER}/profile", status=profile, json=PROFILE if profile == 200 else {"x": 1})
    internal.on("GET", f"/internal/profile/users/{USER}/stats", status=stats, json=STATS if stats == 200 else {"x": 1})
    internal.on("GET", "/internal/logic/games", status=games, json=GAMES if games == 200 else {"x": 1})


def test_home_all_sections(env):
    client, internal = env
    home_routes(internal)
    r = client.get("/home", headers=auth())
    assert r.status_code == 200
    assert r.json() == {
        "profile": PROFILE,
        "stats": STATS,
        "recentGames": GAMES["items"],
        "unavailable": [],
    }
    games_call = next(c for c in internal.calls if c.url.path == "/internal/logic/games")
    assert games_call.url.params["limit"] == "5" and games_call.url.params["userId"] == USER


def test_home_partial_failure_is_200_with_unavailable(env):
    client, internal = env
    home_routes(internal, stats=503)
    r = client.get("/home", headers=auth())
    assert r.status_code == 200
    body = r.json()
    assert body["stats"] is None and body["unavailable"] == ["stats"]
    assert body["profile"] == PROFILE and body["recentGames"] == GAMES["items"]


def test_home_timeout_in_one_section(env):
    client, internal = env
    home_routes(internal)
    internal.on("GET", "/internal/logic/games", exc=httpx.ReadTimeout("lento"))
    r = client.get("/home", headers=auth())
    assert r.status_code == 200 and r.json()["unavailable"] == ["recentGames"]


def test_home_all_failing_but_reachable_is_still_200(env):
    client, internal = env
    home_routes(internal, profile=503, stats=503, games=503)
    r = client.get("/home", headers=auth())
    assert r.status_code == 200
    assert r.json()["unavailable"] == ["profile", "stats", "recentGames"]


def test_home_503_when_no_service_is_reachable(env):
    client, internal = env
    for path in [f"/internal/profile/users/{USER}/profile", f"/internal/profile/users/{USER}/stats", "/internal/logic/games"]:
        internal.on("GET", path, exc=httpx.ConnectError("caído"))
    r = client.get("/home", headers=auth())
    assert r.status_code == 503 and r.json()["error"]["code"] == "SERVICES_UNAVAILABLE"


def test_other_routes_503_when_unreachable(env):
    client, internal = env
    internal.on("GET", f"/internal/profile/users/{USER}/profile", exc=httpx.ConnectError("caído"))
    r = client.get("/profile/me", headers=auth())
    assert r.status_code == 503 and r.json()["error"]["code"] == "SERVICES_UNAVAILABLE"


def test_circuit_breaker_opens_and_skips_calls(env):
    """Tras 5 fallos seguidos de Profile, el gateway responde 503 al instante sin llamarlo;
    Game Logic (otro circuito) sigue respondiendo."""
    from orchestration import breaker

    breaker.configure(failure_threshold=5, open_seconds=60)
    client, internal = env
    path = f"/internal/profile/users/{USER}/profile"
    internal.on("GET", path, exc=httpx.ConnectError("caído"))
    internal.on("GET", f"/internal/logic/games/{GAME}", json=state())

    for _ in range(8):
        r = client.get("/profile/me", headers=auth())
        assert r.status_code == 503 and r.json()["error"]["code"] == "SERVICES_UNAVAILABLE"

    assert sum(1 for c in internal.calls if c.url.path == path) == 5
    assert breaker.registry().get("profile").state == "open"
    assert breaker.registry().get("logic").state == "closed"


def test_refuses_to_start_without_jwt_secret(monkeypatch):
    monkeypatch.setattr(main, "JWT_SECRET", "")
    with pytest.raises(RuntimeError):
        with TestClient(main.app):
            pass


# ------------------------------------------------ Lista de partidas (GamesPage, contrato 4.1)


def test_plain_list_is_no_longer_accepted(env):
    """El gateway ya no convierte listas planas: una lista simple es una respuesta inesperada (502)."""
    client, internal = env
    internal.on("GET", "/internal/logic/games", json=[{"gameId": GAME, "mode": "local"}])
    r = client.get("/games", headers=auth())
    assert r.status_code == 502 and r.json()["error"]["code"] == "UPSTREAM_ERROR"


def test_old_game_logic_format_is_not_accepted(env):
    """{ matches, cursor } (formato anterior de Game Logic) tampoco se convierte."""
    client, internal = env
    internal.on("GET", "/internal/logic/games", json={"matches": [], "cursor": 1})
    assert client.get("/games", headers=auth()).status_code == 502


def test_empty_last_page_passes_through(env):
    client, internal = env
    page = {"items": [], "nextCursor": None}
    internal.on("GET", "/internal/logic/games", json=page)
    assert client.get("/games?cursor=abc", headers=auth()).json() == page


def test_paginated_list_passes_through_untouched(env):
    client, internal = env
    page = {"items": [{"gameId": GAME, "mode": "multiplayer", "matchId": MATCH}], "nextCursor": "opaco"}
    internal.on("GET", "/internal/logic/games", json=page)
    assert client.get("/games?cursor=abc", headers=auth()).json() == page


def test_home_takes_recent_games_from_gamespage(env):
    client, internal = env
    home_routes(internal)
    items = [{"gameId": f"00000000-0000-4000-8000-{i:012d}", "mode": "local", "matchId": None} for i in range(5)]
    internal.on("GET", "/internal/logic/games", json={"items": items, "nextCursor": "opaco"})
    body = client.get("/home", headers=auth()).json()
    assert body["recentGames"] == items and body["unavailable"] == []


def test_home_unexpected_games_shape_is_unavailable(env):
    client, internal = env
    home_routes(internal)
    internal.on("GET", "/internal/logic/games", json={"raro": True})
    body = client.get("/home", headers=auth()).json()
    assert body["recentGames"] is None and body["unavailable"] == ["recentGames"]


# ------------------------------------------- JWT solo HS256 y catálogo 4.12


@pytest.mark.parametrize("alg", ["HS384", "HS512"])
def test_jwt_other_hmac_algorithms_are_rejected(env, alg):
    client, internal = env
    r = client.get("/profile/me", headers=auth(alg=alg))
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHORIZED"
    assert internal.calls == []


@pytest.mark.parametrize("alg", ["HS384", "HS512", "RS256", "none"])
def test_startup_rejects_non_hs256_algorithm(monkeypatch, alg):
    monkeypatch.setattr(main, "JWT_ALGORITHM", alg)
    with pytest.raises(RuntimeError, match="HS256"):
        main._validate_config()


def test_startup_rejects_missing_secret(monkeypatch):
    monkeypatch.setattr(main, "JWT_SECRET", "")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        main._validate_config()


CATALOG_CODES = {
    "VALIDATION_ERROR", "UNAUTHORIZED", "INVALID_CREDENTIALS", "NOT_FOUND", "GAME_NOT_FOUND",
    "MATCH_NOT_FOUND", "USERNAME_TAKEN", "INTERNAL_ERROR", "UPSTREAM_ERROR", "SERVICES_UNAVAILABLE",
}


def test_wrong_method_is_not_found_not_405(env):
    client, _ = env
    r = client.post("/profile/me", headers=auth())
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"


def test_unformatted_409_and_422_become_upstream_error(env):
    client, internal = env
    internal.on("GET", f"/internal/logic/games/{GAME}", status=409, json={"x": 1})
    r = client.get(f"/games/{GAME}", headers=auth())
    assert r.status_code == 502 and r.json()["error"]["code"] == "UPSTREAM_ERROR"

    internal.on("GET", f"/internal/logic/games/{GAME}", status=422, json={"x": 1})
    r = client.get(f"/games/{GAME}", headers=auth())
    assert r.status_code == 502 and r.json()["error"]["code"] == "UPSTREAM_ERROR"


def test_contract_errors_from_services_pass_through(env):
    client, internal = env
    body = {"error": {"code": "GAME_NOT_FOUND", "message": "No existe"}}
    internal.on("GET", f"/internal/logic/games/{GAME}", status=404, json=body)
    r = client.get(f"/games/{GAME}", headers=auth())
    assert r.status_code == 404 and r.json() == body


def test_gateway_only_emits_catalog_codes(env):
    client, internal = env
    responses = [
        client.post("/profile/me", headers=auth()),                      # método no permitido
        client.get("/no-existe", headers=auth()),                        # ruta inexistente
        client.get("/profile/me"),                                       # sin sesión
        client.get("/games?limit=0", headers=auth()),                    # validación
        client.post("/auth/login", json={}),                             # validación
        client.get(f"/games/{GAME}", headers=auth()),                    # destino responde 500 sin formato
    ]
    for r in responses:
        assert r.json()["error"]["code"] in CATALOG_CODES, r.json()


# ----------------------------------------------- secreto mínimo de 32 bytes (contrato 8.5)


@pytest.mark.parametrize("secret", ["corto", "x" * 31, "ñ" * 15])  # 15 ñ = 30 bytes
def test_startup_rejects_short_secret(monkeypatch, secret):
    monkeypatch.setattr(main, "JWT_SECRET", secret)
    with pytest.raises(RuntimeError, match="32 bytes"):
        main._validate_config()


@pytest.mark.parametrize("secret", ["x" * 32, "ñ" * 16])  # 16 ñ = 32 bytes
def test_startup_accepts_32_bytes(monkeypatch, secret):
    monkeypatch.setattr(main, "JWT_SECRET", secret)
    main._validate_config()
