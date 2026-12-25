"""Cuota de seguridad autenticada. Auth conserva el registro común en MySQL."""

import re

from fastapi import Request
from fastapi.responses import JSONResponse

from . import upstream
from .errors import GatewayError, UpstreamUnreachable, is_contract_error, payload_of


class RateLimitExceeded(GatewayError):
    def __init__(self, retry_after: str):
        super().__init__(429, "RATE_LIMIT_EXCEEDED", "Se agotó la cuota de esta operación")
        self.retry_after = retry_after


async def rate_limit_error_handler(_: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": exc.code, "message": exc.message}},
        status_code=exc.status,
        headers={"Retry-After": exc.retry_after},
    )


async def enforce(request: Request, auth_url: str, operation: str) -> None:
    response = await upstream.call(
        request.app.state.client, auth_url, "auth", "POST", f"/quota/{operation}",
        headers={"Authorization": f"Bearer {request.state.auth_token}"},
        timeout=3, circuit_key="auth-quota",
    )
    if response.status_code == 204:
        return
    if response.status_code == 401:
        raise GatewayError(401, "UNAUTHORIZED", "Sesión ausente, inválida o vencida")
    if response.status_code == 429:
        retry = response.headers.get("Retry-After", "")
        payload = payload_of(response)
        if (re.fullmatch(r"[1-9][0-9]?", retry) and int(retry) <= 60
                and is_contract_error(payload) and payload["error"]["code"] == "RATE_LIMIT_EXCEEDED"):
            raise RateLimitExceeded(retry)
    # Una respuesta desconocida nunca autoriza el trabajo aguas abajo.
    raise UpstreamUnreachable()
