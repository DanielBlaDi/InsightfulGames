"""API Gateway web (contrato técnico definitivo, sección 7).

- Valida la sesión: cookie `session` primero, Bearer después (HS256, exige exp y sub).
- Pone X-User-Id a partir del sub; nunca usa el que envía el cliente.
- Emite y borra la cookie de sesión.
- Rutas públicas (7.4.1) y dos WebSocket (validan Origin y sesión, en ese orden).
- Orquesta los flujos de usuario (orchestration/). No expone ninguna ruta /internal:
  ningún servicio llama al gateway.
"""

import asyncio
import inspect
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from typing import Any

import httpx
import jwt
import websockets
from fastapi import Depends, FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

import pgn
from orchestration import (
    account,
    analyses,
    breaker,
    logic,
    multiplayer,
    single_player,
    upstream,
    ws_session,
)
from orchestration.context import BackgroundTasks, Ctx, GameLocks
from orchestration.errors import FlowError
from orchestration.errors import (
    NOT_FOUND_CODE,
    GatewayError,
    UpstreamTimeout,  # noqa: F401  (reexportados: los usan los tests y los flows)
    UpstreamUnreachable,  # noqa: F401
    is_contract_error,
    payload_of,
    translate_error,
    upstream_flow_error,
)
from orchestration.visibility import is_visible

# --------------------------------------------------------------------------- #
# Configuración
# --------------------------------------------------------------------------- #

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("gateway.web")
logging.getLogger("httpx").setLevel(logging.WARNING)

JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM") or "HS256"
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "15"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").strip().lower() == "true"

SESSION_COOKIE = "session"
SESSION_MAX_AGE = 3600
MAX_PAGE_SIZE = 20

# nombre lógico del servicio  ->  URL base (se llama a {url}/internal/{nombre}/...)
UPSTREAMS: dict[str, str] = {
    name: url.rstrip("/")
    for name, url in {
        "auth": os.getenv("AUTH_URL", "http://auth-component:8081"),
        "logic": os.getenv("GAME_LOGIC_URL", "http://game-logic-component:8082"),
        "single-player": os.getenv("SINGLE_PLAYER_URL", "http://single-player-component:8083"),
        "multiplayer": os.getenv("MULTIPLAYER_URL", "http://multiplayer-component:8084"),
        "tutor": os.getenv("TUTOR_URL", "http://tutor-component:8085"),
        "engine": os.getenv("BOTCITO_URL", "http://botcito-component:8086"),
        "profile": os.getenv("PROFILE_URL", "http://profile-stats-component:8087"),
    }.items()
}

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
ORIGIN_RE = re.compile(r"^https?://[a-z0-9.-]+(:\d+)?$")

WS_ALLOWED_ORIGINS: frozenset[str] = frozenset()


def _validate_config() -> None:
    """El gateway no arranca con configuración insegura (7.4.4 y 7.3)."""
    global WS_ALLOWED_ORIGINS
    if len(JWT_SECRET.encode()) < 32:
        raise RuntimeError("JWT_SECRET es obligatoria y debe tener al menos 32 bytes")
    if JWT_ALGORITHM != "HS256":
        raise RuntimeError("JWT_ALGORITHM debe ser HS256")
    origins = [
        o.strip().lower()
        for o in os.getenv("WS_ALLOWED_ORIGINS", "").split(",")
        if o.strip()
    ]
    if not origins:
        raise RuntimeError("WS_ALLOWED_ORIGINS es obligatoria")
    for origin in origins:
        if not ORIGIN_RE.match(origin):
            raise RuntimeError(
                f"WS_ALLOWED_ORIGINS inválido: {origin!r} "
                "(use esquema://host[:puerto], sin barra final ni comodines)"
            )
    WS_ALLOWED_ORIGINS = frozenset(origins)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _validate_config()
    app.state.client = httpx.AsyncClient(timeout=upstream.timeouts(HTTP_TIMEOUT), follow_redirects=False)
    app.state.locks = GameLocks()
    app.state.tasks = BackgroundTasks()
    logger.info("Gateway web listo; orígenes WebSocket: %s", sorted(WS_ALLOWED_ORIGINS))
    try:
        yield
    finally:
        # Una jugada ya aceptada por Game Logic debe publicarse aunque el cliente se haya ido
        await app.state.tasks.drain(timeout=2 * HTTP_TIMEOUT)
        await app.state.client.aclose()


app = FastAPI(title="Insightful Games - API Gateway web", lifespan=lifespan)

# --------------------------------------------------------------------------- #
# Errores (formato común, 4.1)
# --------------------------------------------------------------------------- #


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message}},
    )


@app.exception_handler(GatewayError)
async def gateway_error_handler(_: Request, exc: GatewayError):
    return error_response(exc.status, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, __: RequestValidationError):
    return error_response(400, "VALIDATION_ERROR", "Campos faltantes o con formato inválido")


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_: Request, exc: StarletteHTTPException):
    if exc.status_code in (404, 405):  # el catálogo no tiene 405
        return error_response(404, "NOT_FOUND", "Ruta inexistente")
    if exc.status_code == 400:
        return error_response(400, "VALIDATION_ERROR", "Campos faltantes o con formato inválido")
    if exc.status_code == 401:
        return error_response(401, "UNAUTHORIZED", "Sesión ausente, inválida o vencida")
    return error_response(500, "INTERNAL_ERROR", "Error inesperado")


@app.exception_handler(Exception)
async def unhandled_error_handler(_: Request, exc: Exception):
    logger.exception("Error no controlado: %s", type(exc).__name__)
    return error_response(500, "INTERNAL_ERROR", "Error inesperado")


@app.middleware("http")
async def no_store(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


# --------------------------------------------------------------------------- #
# Sesión (cookie primero, luego Bearer)
# --------------------------------------------------------------------------- #


def user_from_token(token: str | None) -> str | None:
    """userId (claim sub, debe ser UUID) o None si el token no es válido."""
    if not token:
        return None
    try:
        claims = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
    except jwt.PyJWTError:
        return None
    sub = claims.get("sub")
    return sub if isinstance(sub, str) and UUID_RE.match(sub) else None


def current_user(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        scheme, _, value = (request.headers.get("authorization") or "").partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            token = value.strip()
    user_id = user_from_token(token)
    if user_id is None:
        raise GatewayError(401, "UNAUTHORIZED", "Sesión ausente, inválida o vencida")
    return user_id


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_MAX_AGE, path="/",
        httponly=True, samesite="lax", secure=COOKIE_SECURE,
    )


def _clear_session_cookie(response: Response) -> None:
    response.set_cookie(
        SESSION_COOKIE, "", max_age=0, path="/",
        httponly=True, samesite="lax", secure=COOKIE_SECURE,
    )


# --------------------------------------------------------------------------- #
# Reenvío HTTP
# --------------------------------------------------------------------------- #


async def forward(
    request: Request,
    method: str,
    service: str,
    path: str,
    *,
    user_id: str | None = None,
    params: Any = None,
    timeout: float | None = None,
) -> httpx.Response:
    """Llama a {servicio}/internal/{service}{path}. X-User-Id solo se pone si
    se pasa user_id (siempre el sub validado del JWT)."""
    headers = {"Accept": request.headers.get("accept") or "application/json"}

    body = None
    if method not in ("GET", "HEAD"):
        body = await request.body()
        if body:
            headers["Content-Type"] = request.headers.get("content-type") or "application/json"
    if request.headers.get("idempotency-key"):
        headers["Idempotency-Key"] = request.headers["idempotency-key"]

    return await upstream.call(
        request.app.state.client, UPSTREAMS[service], service, method, path,
        user_id=user_id, params=params, content=body, headers=headers,
        timeout=timeout or HTTP_TIMEOUT,
    )


_payload = payload_of
_is_contract_error = is_contract_error


def relay(
    response: httpx.Response,
    *,
    service: str,
    conflict_code: str | None = None,
    unauthorized_code: str = "UNAUTHORIZED",
) -> Response:
    """Entrega la respuesta del servicio a un cliente. Los errores con formato
    común pasan tal cual; los que no lo tienen se traducen según el servicio."""
    extra: dict[str, str] = {}
    if response.headers.get("idempotency-replayed"):
        extra["Idempotency-Replayed"] = response.headers["idempotency-replayed"]

    status = response.status_code
    payload = _payload(response)

    if response.is_success:
        if status == 204 or not response.content:
            return Response(status_code=status, headers=extra)
        if payload is None:
            return error_response(502, "UPSTREAM_ERROR", "Respuesta inesperada del servicio")
        return JSONResponse(status_code=status, content=payload, headers=extra)

    if _is_contract_error(payload):
        return JSONResponse(status_code=status, content=payload, headers=extra)

    out_status, code, message = translate_error(
        status,
        service=service,
        conflict_code=conflict_code,
        unauthorized_code=unauthorized_code,
        not_found_codes=NOT_FOUND_CODE,
    )
    return error_response(out_status, code, message) if not extra else JSONResponse(
        status_code=out_status,
        content={"error": {"code": code, "message": message}},
        headers=extra,
    )


async def _public(
    request: Request, method: str, service: str, path: str,
    user_id: str | None = None, **kwargs: Any,
) -> Response:
    return relay(
        await forward(request, method, service, path, user_id=user_id, **kwargs),
        service=service,
    )


def _ctx(conn: Request | WebSocket) -> Ctx:
    """Contexto de los flows con estado (juego en vivo), para una petición REST o un WebSocket."""
    state = conn.app.state
    if getattr(state, "locks", None) is None:  # p. ej. tests que sustituyen app.state.client
        state.locks = GameLocks()
    if getattr(state, "tasks", None) is None:
        state.tasks = BackgroundTasks()
    return Ctx(
        client=state.client,
        upstreams=UPSTREAMS,
        locks=state.locks,
        timeout=HTTP_TIMEOUT,
        tasks=state.tasks,
    )


def _not_found(code: str) -> JSONResponse:
    return error_response(404, code, "La partida no existe o no es visible")


# --------------------------------------------------------------------------- #
# Health
# --------------------------------------------------------------------------- #


@app.get("/health")
async def health():
    return {"status": "ok"}


# --------------------------------------------------------------------------- #
# Auth
# --------------------------------------------------------------------------- #


@app.post("/auth/register")
async def register(request: Request):
    response = await forward(request, "POST", "auth", "/register")
    return relay(response, service="auth", conflict_code="USERNAME_TAKEN")


@app.post("/auth/login")
async def login(request: Request):
    response = await forward(request, "POST", "auth", "/login")
    result = relay(response, service="auth", unauthorized_code="INVALID_CREDENTIALS")
    if response.status_code != 200:
        return result
    payload = _payload(response)
    token = payload.get("accessToken") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token:
        return error_response(502, "UPSTREAM_ERROR", "Respuesta inesperada del servicio")
    _set_session_cookie(result, token)
    return result


@app.post("/auth/logout")
async def logout():
    response = Response(status_code=204)
    _clear_session_cookie(response)
    return response


@app.delete("/auth/account")
async def delete_account(request: Request, user_id: str = Depends(current_user)):
    # El gateway orquesta la saga (Auth ya no llama a nadie): ver orchestration/account.py
    await account.delete_account(request.app.state.client, UPSTREAMS, user_id, timeout=HTTP_TIMEOUT)
    result = Response(status_code=204)
    _clear_session_cookie(result)
    return result


# --------------------------------------------------------------------------- #
# Partidas local y vs_bot (Single Player) e historial (Game Logic)
# --------------------------------------------------------------------------- #


@app.post("/games")
async def create_game(request: Request, user_id: str = Depends(current_user)):
    state = await single_player.create(_ctx(request), user_id, await request.body())
    return JSONResponse(status_code=201, content=state)


@app.get("/games")
async def list_games(
    request: Request,
    limit: int | None = Query(default=None, ge=1),
    cursor: str | None = Query(default=None, max_length=512),
    user_id: str = Depends(current_user),
):
    params: dict[str, Any] = {
        "userId": user_id,  # siempre el sub, nunca el del cliente
        "limit": min(limit, MAX_PAGE_SIZE) if limit else MAX_PAGE_SIZE,
    }
    if cursor:
        params["cursor"] = cursor
    return await _public(request, "GET", "logic", "/games", params=params)


@app.get("/games/{game_id}")
async def get_game(game_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(game_id):
        return _not_found("GAME_NOT_FOUND")
    state = await single_player.get_game(_ctx(request), user_id, game_id)
    return JSONResponse(content=state)


# --- Interoperabilidad: exportar e importar PGN (P4) ---


@app.get("/games/{game_id}/pgn")
async def export_game_pgn(game_id: str, request: Request, user_id: str = Depends(current_user)):
    """Descarga la partida en PGN. Misma visibilidad que el análisis: participante o partida shared."""
    if not UUID_RE.match(game_id):
        return _not_found("GAME_NOT_FOUND")
    game = await logic.get_game(request.app.state.client, UPSTREAMS, game_id, timeout=HTTP_TIMEOUT)
    if not is_visible(game, user_id):
        return _not_found("GAME_NOT_FOUND")
    try:
        text = pgn.export_pgn(game)
    except ValueError:
        logger.error("Partida %s incoherente: no se pudo exportar a PGN", game_id)
        return error_response(502, "UPSTREAM_ERROR", "La partida guardada no se pudo convertir a PGN")
    return Response(
        content=text,
        media_type="application/x-chess-pgn; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="partida-{game_id}.pgn"'},
    )


@app.post("/games/import")
async def import_game_pgn(request: Request, user_id: str = Depends(current_user)):
    """Importa una partida terminada desde PGN ({"pgn": "...", "visibility": "private"|"shared"}).
    El gateway la interpreta (pgn.parse_import) y Game Logic revalida cada jugada antes de guardarla.
    La partida importada no publica game.finished: no cambia las estadísticas."""
    raw = await request.body()
    if len(raw) > 2 * pgn.PGN_MAX_BYTES:  # el JSON escapa saltos de línea y comillas
        return error_response(400, "VALIDATION_ERROR", f"El PGN supera el máximo de {pgn.PGN_MAX_BYTES // 1024} KB")
    try:
        body = json.loads(raw) if raw.strip() else None
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return error_response(400, "VALIDATION_ERROR", "El cuerpo debe ser un JSON con el campo pgn")
    visibility = body.get("visibility", "private")
    if visibility not in ("private", "shared"):
        return error_response(400, "VALIDATION_ERROR", 'visibility debe ser "private" o "shared"')
    try:
        parsed = pgn.parse_import(body.get("pgn"))
    except pgn.PgnError as exc:
        return error_response(400, "VALIDATION_ERROR", str(exc))

    response = await upstream.call(
        request.app.state.client, UPSTREAMS["logic"], "logic", "POST", "/games/import",
        json={"userId": user_id, "visibility": visibility, **parsed}, timeout=HTTP_TIMEOUT,
    )
    if response.status_code != 201:
        raise upstream_flow_error(response, "Game Logic")
    state = payload_of(response)
    if not isinstance(state, dict):
        return error_response(502, "UPSTREAM_ERROR", "Respuesta inesperada de Game Logic")
    return JSONResponse(status_code=201, content=state)


@app.post("/games/{game_id}/resign")
async def resign_game(game_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(game_id):
        return _not_found("GAME_NOT_FOUND")
    state = await single_player.resign(_ctx(request), user_id, game_id, await request.body())
    return JSONResponse(content=state)


@app.patch("/games/{game_id}/visibility")
async def game_visibility(game_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(game_id):
        return _not_found("GAME_NOT_FOUND")
    state = await single_player.change_visibility(_ctx(request), user_id, game_id, await request.body())
    return JSONResponse(content=state)


# --------------------------------------------------------------------------- #
# Multijugador
# --------------------------------------------------------------------------- #


@app.post("/matches")
async def create_match(request: Request, user_id: str = Depends(current_user)):
    invitation, replayed = await multiplayer.create(
        _ctx(request), user_id, request.headers.get("idempotency-key", ""), await request.body()
    )
    headers = {"Idempotency-Replayed": "true"} if replayed else None
    return JSONResponse(status_code=201, content=invitation, headers=headers)


@app.post("/matches/{match_id}/join")
async def join_match(match_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(match_id):
        return _not_found("MATCH_NOT_FOUND")
    return JSONResponse(content=await multiplayer.join(_ctx(request), user_id, match_id))


@app.get("/matches/{match_id}")
async def get_match(match_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(match_id):
        return _not_found("MATCH_NOT_FOUND")
    return JSONResponse(content=await multiplayer.get(_ctx(request), user_id, match_id))


@app.post("/matches/{match_id}/resign")
async def resign_match(match_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(match_id):
        return _not_found("MATCH_NOT_FOUND")
    return JSONResponse(content=await multiplayer.resign(_ctx(request), user_id, match_id))


@app.patch("/matches/{match_id}/visibility")
async def match_visibility(match_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(match_id):
        return _not_found("MATCH_NOT_FOUND")
    state = await multiplayer.change_visibility(_ctx(request), user_id, match_id, await request.body())
    return JSONResponse(content=state)


# --------------------------------------------------------------------------- #
# Tutor
# --------------------------------------------------------------------------- #


@app.post("/tutor/analyses")
async def create_analysis(request: Request, user_id: str = Depends(current_user)):
    # El gateway lee la partida en Game Logic y comprueba la visibilidad: el Tutor no llama a nadie
    response = await analyses.create(
        request.app.state.client, UPSTREAMS, user_id, await request.body(), timeout=HTTP_TIMEOUT
    )
    return relay(response, service="tutor")


@app.get("/tutor/analyses/{analysis_id}")
async def get_analysis(analysis_id: str, request: Request, user_id: str = Depends(current_user)):
    if not UUID_RE.match(analysis_id):
        return error_response(404, "ANALYSIS_NOT_FOUND", "El análisis no existe o no es visible")
    response = await analyses.read(
        request.app.state.client, UPSTREAMS, user_id, analysis_id, timeout=HTTP_TIMEOUT
    )
    return relay(response, service="tutor")


@app.get("/tutor/analyses/{analysis_id}/result")
async def get_analysis_result(
    analysis_id: str, request: Request, user_id: str = Depends(current_user)
):
    if not UUID_RE.match(analysis_id):
        return error_response(404, "ANALYSIS_NOT_FOUND", "El análisis no existe o no es visible")
    response = await analyses.read(
        request.app.state.client, UPSTREAMS, user_id, analysis_id,
        suffix="/result", timeout=HTTP_TIMEOUT,
    )
    return relay(response, service="tutor")


# --------------------------------------------------------------------------- #
# Perfil y estadísticas (la identidad sale del JWT, no del cliente)
# --------------------------------------------------------------------------- #


@app.get("/profile/me")
async def profile_me(request: Request, user_id: str = Depends(current_user)):
    return await _public(request, "GET", "profile", f"/users/{user_id}/profile")


@app.get("/stats/me")
async def stats_me(request: Request, user_id: str = Depends(current_user)):
    return await _public(request, "GET", "profile", f"/users/{user_id}/stats")


# --------------------------------------------------------------------------- #
# WebSocket: aceptar -> Origin -> sesión -> id -> servicio
# --------------------------------------------------------------------------- #

_WS_HEADERS_KW = (
    "additional_headers"
    if "additional_headers" in inspect.signature(websockets.connect).parameters
    else "extra_headers"
)


def _ws_url(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return f"{base}{path}"


async def _safe_close(ws: WebSocket, code: int, reason: str = "") -> None:
    try:
        await ws.close(code=code, reason=reason[:100])
    except Exception:  # noqa: BLE001  (el cliente ya se fue)
        pass


def _close_code_for_client(code: int | None) -> int:
    if code is None or code == 1005:
        return 1000
    if code in (1000, 1001, 1011) or 3000 <= code <= 4999:
        return code  # conserva 4401/4404 de Single Player y Multiplayer
    return 1011


async def _proxy_websocket(
    client_ws: WebSocket, service: str, resource_id: str, resource: str
) -> None:
    # Se acepta primero: un rechazo antes del accept llegaría al navegador como 1006
    await client_ws.accept()

    origin = (client_ws.headers.get("origin") or "").strip().lower()
    if not origin or origin == "null" or origin not in WS_ALLOWED_ORIGINS:
        logger.warning("WebSocket rechazado: Origin no permitido")
        await _safe_close(client_ws, 4403, "Origin no permitido")
        return

    user_id = user_from_token(client_ws.cookies.get(SESSION_COOKIE))
    if user_id is None:
        await _safe_close(client_ws, 4401, "Sesión inválida o vencida")
        return

    if not UUID_RE.match(resource_id):
        await _safe_close(client_ws, 4404, "Partida inexistente o ajena")
        return

    # Single Player: el gateway orquesta las acciones del cliente (jugadas, rendición, turno del bot);
    # el hub solo mantiene la sesión. Primero se comprueba aquí que el usuario participe.
    ctx = _ctx(client_ws)
    live: dict[str, Any] | None = None
    if service == "single-player":
        try:
            live = await single_player.participant_game(ctx, user_id, resource_id)
        except FlowError as exc:
            await _safe_close(
                client_ws, 4404 if exc.status == 404 else 1011,
                "Partida inexistente o ajena" if exc.status == 404 else "Servicio no disponible",
            )
            return
        except GatewayError:
            await _safe_close(client_ws, 1011, "Servicio no disponible")
            return

    upstream_url = _ws_url(
        UPSTREAMS[service], f"/internal/{service}/ws/{resource}/{resource_id}"
    )
    logger.info("WebSocket %s/%s", service, resource_id)

    # Circuit Breaker del hub: con el circuito abierto no se intenta conectar (1013 = reintenta luego)
    cb = breaker.registry().get(service)
    if not cb.allow():
        await _safe_close(client_ws, 1013, "Servicio temporalmente no disponible")
        return
    cb_outcome: str | None = None  # "ok" | "fail" una vez conocido el resultado de la conexión

    # Un solo escritor a la vez hacia el cliente: lo que llega del hub y las respuestas del gateway
    send_lock = asyncio.Lock()

    async def send_text(text: str) -> None:
        async with send_lock:
            await client_ws.send_text(text)

    async def send_json(payload: dict[str, Any]) -> None:
        try:
            await send_text(json.dumps(payload))
        except Exception:  # noqa: BLE001  (el cliente ya se fue)
            logger.info("No se pudo enviar %s: el cliente se desconectó", payload.get("type"))

    queue = None
    try:
        async with websockets.connect(
            upstream_url,
            open_timeout=8,
            close_timeout=3,
            max_size=2**20,
            **{_WS_HEADERS_KW: {"X-User-Id": user_id}},
        ) as upstream:
            cb_outcome = "ok"
            cb.record_success()

            if live is not None:
                queue, _ = ws_session.start_frame_worker(ctx, user_id, resource_id, send_json)
                # Si le toca al bot (p. ej. Botcito estaba caído), se retoma en segundo plano
                if single_player.is_bot_turn(live):
                    ctx.tasks.spawn(single_player.resume_bot_if_needed(ctx, live))
            elif service == "multiplayer":
                # Jugadas, rendición y tablas las atiende el gateway; solo el ping llega al hub
                queue, _ = ws_session.start_frame_worker(ctx, user_id, resource_id, send_json, match=True)

            async def client_to_upstream():
                while True:
                    text = await client_ws.receive_text()
                    if queue is None or (service == "multiplayer" and ws_session.is_ping(text)):
                        await upstream.send(text)  # el hub atiende el ping (y, sin cola, todo el tráfico)
                    else:
                        queue.put_nowait(text)  # lo atiende el gateway, no el hub

            async def upstream_to_client():
                async for message in upstream:
                    if isinstance(message, str):
                        await send_text(message)
                    else:
                        async with send_lock:
                            await client_ws.send_bytes(message)

            tasks = [
                asyncio.create_task(client_to_upstream()),
                asyncio.create_task(upstream_to_client()),
            ]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

            upstream_code = getattr(upstream, "close_code", None)
            upstream_reason = getattr(upstream, "close_reason", "") or ""

        await _safe_close(client_ws, _close_code_for_client(upstream_code), upstream_reason)

    except WebSocketDisconnect:
        logger.info("Cliente desconectado de %s/%s", service, resource_id)

    except Exception as exc:  # noqa: BLE001
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None) or getattr(exc, "status_code", None)
        logger.warning("Error en WebSocket %s: %s", service, type(exc).__name__)
        if cb_outcome is None:
            # Falló la conexión con el hub: un rechazo 4xx significa que el hub respondió
            if status in (401, 403, 404):
                cb_outcome = "ok"
                cb.record_success()
            else:
                cb_outcome = "fail"
                cb.record_failure()
        if status in (401, 403):
            await _safe_close(client_ws, 4401, "Sesión inválida o vencida")
        elif status == 404:
            await _safe_close(client_ws, 4404, "Partida inexistente o ajena")
        else:
            await _safe_close(client_ws, 1011, "Servicio no disponible")

    finally:
        if cb_outcome is None:
            cb.record_abandoned()  # el cliente se fue antes de saber si el hub respondía
        if queue is not None:
            # El trabajador termina lo que ya aceptó (una jugada en Game Logic no se deja a medias)
            queue.put_nowait(None)


@app.websocket("/ws/games/{game_id}")
async def ws_games(websocket: WebSocket, game_id: str):
    await _proxy_websocket(websocket, "single-player", game_id, "games")


@app.websocket("/ws/matches/{match_id}")
async def ws_matches(websocket: WebSocket, match_id: str):
    await _proxy_websocket(websocket, "multiplayer", match_id, "matches")
