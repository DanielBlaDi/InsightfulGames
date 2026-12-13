"""Clientes LLM: Mock para generación determinista y OpenAI-compatible para proveedores reales.

Los proveedores compatibles con OpenAI (OpenAI, Gemini, Ollama, Groq, OpenRouter, etc.)
aceptan solicitudes en formato Chat Completions con endpoint /v1/chat/completions.
"""
from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Protocol

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


class LLM(Protocol):
    """Protocolo para proveedores de lenguaje."""

    def completar(self, sistema: str, usuario: str) -> str:
        """Genera una respuesta con los prompts dados.

        Args:
            sistema: Prompt del sistema (instrucciones del tutor)
            usuario: Prompt del usuario (contexto y pregunta)

        Returns:
            Texto generado por el LLM
        """
        ...


class MockLLM:
    """Explicación determinista sin red. Ideal para desarrollo y fallback.

    Cuando se usa con generate_explanation_with_llm, este devuelve un placeholder
    que es reemplazado por build_mock_explanation.
    """

    def completar(self, sistema: str, usuario: str) -> str:
        """Placeholder. La explicación real la genera generate_explanation_with_llm."""
        return "[MockLLM]"


class OpenAICompatLLM:
    """Cliente HTTP compatible con OpenAI Chat Completions API.

    Funciona con múltiples proveedores:
    - OpenAI: https://api.openai.com/v1
    - Gemini: https://generativelanguage.googleapis.com/v1beta/openai
    - Ollama: http://localhost:11434/v1
    - Groq: https://api.groq.com/v1
    - OpenRouter: https://openrouter.ai/api/v1
    """

    _DEFAULT_TIMEOUT = 15.0
    _DEFAULT_MAX_RETRIES = 1

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = _DEFAULT_TIMEOUT,
        max_retries: int = _DEFAULT_MAX_RETRIES,
    ):
        if not api_key or not model:
            raise ValueError("LLM_API_KEY y LLM_MODEL son obligatorios")

        self._base_url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_s
        self._max_retries = max_retries
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def completar(self, sistema: str, usuario: str) -> str:
        """Genera una respuesta llamando al endpoint del proveedor.

        Raises:
            LLMError: Si el proveedor devuelve un error o la respuesta no es válida.
            TimeoutError: Si se agota el tiempo de espera.
        """
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": sistema},
                {"role": "user", "content": usuario},
            ],
        }

        last_error: LLMError | None = None

        for attempt in range(self._max_retries + 1):
            try:
                response = httpx.post(
                    self._base_url,
                    json=body,
                    headers=self._headers,
                    timeout=self._timeout,
                )

                if response.is_error:
                    error = _parse_error(response)
                    last_error = LLMError(
                        f"{error['message'][:200]}",
                        status_code=response.status_code,
                        provider_error=error.get("type", "unknown"),
                        retryable=error.get("retryable", False),
                    )

                    if error.get("retryable") and attempt < self._max_retries:
                        wait = error.get("retry_after", 1.0) * (2 ** attempt)
                        time.sleep(min(wait, 30.0))
                        continue

                    raise last_error

                # Parsear respuesta
                data = response.json()
                return _extract_text_from_response(data)

            except httpx.TimeoutException as e:
                last_error = LLMTimeoutError(
                    f"Timeout al conectar con el proveedor LLM: {self._base_url}",
                    timeout_s=self._timeout,
                    retryable=True,
                )
                if attempt < self._max_retries:
                    time.sleep(1.0 * (2 ** attempt))
                    continue
                raise last_error from e

            except httpx.HTTPError as e:
                last_error = LLMConnectionError(
                    f"Error de red al conectar con el proveedor LLM: {type(e).__name__}",
                    retryable=True,
                )
                if attempt < self._max_retries:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
                raise last_error from e

        raise last_error or LLMError("Error desconocido al generar respuesta")


class LLMError(Exception):
    """Error base del proveedor LLM."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_error: str = "unknown",
        retryable: bool = False,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.provider_error = provider_error
        self.retryable = retryable


class LLMTimeoutError(LLMError):
    """Error de timeout al consultar el proveedor."""

    def __init__(self, message: str, timeout_s: float, retryable: bool = True):
        super().__init__(message, retryable=retryable)
        self.timeout_s = timeout_s


class LLMConnectionError(LLMError):
    """Error de conexión al proveedor."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message, retryable=retryable)


def _parse_error(response: httpx.Response) -> dict:
    """Extrae información de error de una respuesta HTTP de error."""
    try:
        body = response.json()
    except json.JSONDecodeError:
        return {"message": response.text[:500], "type": "parse_error"}

    error = body.get("error", body)
    if not isinstance(error, dict):
        return {"message": str(error)[:500], "type": "unknown"}

    message = error.get("message", "")
    if isinstance(message, list):
        message = message[0] if message else ""

    # Detectar errores específicos
    error_type = error.get("type", "unknown")
    retry_after = None

    if response.status_code == 429:
        # Limite de cuota o rate limiting
        if "quota" in message.lower() or "daily" in message.lower() or "rate" in message.lower():
            error_type = "quota_exceeded"
        retry_after = _parse_retry_after(response)

    return {
        "message": str(message)[:500],
        "type": error_type,
        "retryable": response.status_code in (408, 502, 503, 504) or retry_after is not None,
        "retry_after": retry_after or 1.0,
    }


def _parse_retry_after(response: httpx.Response) -> float | None:
    """Extrae el tiempo de espera del header Retry-After o del cuerpo."""
    header = response.headers.get("Retry-After")
    if header:
        try:
            return max(0.1, min(float(header), 30.0))
        except ValueError:
            pass

    try:
        body = response.json()
        error = body.get("error", body)
        if isinstance(error, dict):
            # Gemini puede incluir RetryInfo
            details = error.get("details", [])
            if isinstance(details, list):
                for d in details:
                    if isinstance(d, dict) and "retryDelay" in str(d.get("@type", "")):
                        delay = str(d.get("retryDelay", ""))
                        if delay.endswith("s"):
                            return max(0.1, min(float(delay[:-1]), 30.0))
    except (json.JSONDecodeError, KeyError, TypeError):
        pass

    return None


def _extract_text_from_response(data: dict) -> str:
    """Extrae el texto de una respuesta OpenAI-compatible/Gemini.

    Raises:
        LLMError: Si la respuesta no tiene el formato esperado.
    """
    if not isinstance(data, dict):
        raise LLMError(
            f"Respuesta del LLM con tipo {type(data).__name__}; se esperaba un objeto JSON",
            provider_error="format_error",
        )

    choices = data.get("choices", [])
    if not isinstance(choices, list) or not choices:
        # Verificar bloqueos de contenido
        feedback = data.get("prompt_feedback") or data.get("promptFeedback") or {}
        if isinstance(feedback, dict):
            block_reason = feedback.get("block_reason") or feedback.get("blockReason")
            if block_reason:
                raise LLMError(
                    f"El proveedor bloqueó la solicitud: {block_reason}",
                    provider_error="blocked",
                )
        raise LLMError(
            f"Respuesta sin 'choices' válidas. Campos: {list(data.keys())}",
            provider_error="format_error",
        )

    choice = choices[0]
    if not isinstance(choice, dict):
        raise LLMError(
            "choices[0] no es un objeto válido",
            provider_error="format_error",
        )

    message = choice.get("message", {})
    if not isinstance(message, dict):
        finish = str(choice.get("finish_reason", "unknown"))
        if finish.upper() in {"CONTENT_FILTER", "SAFETY", "BLOCKED", "PROHIBITED_CONTENT"}:
            raise LLMError(
                f"Contenido bloqueado por razones de seguridad (finish_reason={finish})",
                provider_error="blocked",
            )
        raise LLMError(
            f"message sin formato válido (finish_reason={finish})",
            provider_error="format_error",
        )

    content = message.get("content")
    if content is None:
        # Verificar refusals o bloqueos
        if message.get("refusal"):
            raise LLMError(
                f"El proveedor rechazó generar contenido: {str(message.get('refusal'))[:200]}",
                provider_error="blocked",
            )
        raise LLMError(
            "La respuesta no incluye contenido textual",
            provider_error="empty_response",
        )

    return content.strip()


def create_llm(settings: Settings) -> LLM:
    """Factory que crea el proveedor LLM según configuración.

    Args:
        settings: Configuración del tutor con campos LLM

    Returns:
        Instancia de LLM (MockLLM o proveedor real)
    """
    provider = settings.llm_provider.lower().strip() if settings.llm_provider else "mock"

    if provider == "mock":
        logger.debug("Usando MockLLM (determinista)")
        return MockLLM()

    if provider in ("openai_compat", "openai", "gemini", "ollama", "groq", "openrouter"):
        if not settings.llm_api_key or not settings.llm_model:
            logger.warning(
                f"LLM configurado en '{provider}' pero faltan LLM_API_KEY o LLM_MODEL. "
                "Se usará MockLLM como fallback."
            )
            return MockLLM()

        base_url = settings.llm_base_url
        # URLs por defecto conocidas
        if not base_url:
            default_urls = {
                "openai": "https://api.openai.com/v1",
                "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
                "ollama": "http://localhost:11434/v1",
                "groq": "https://api.groq.com/v1",
                "openrouter": "https://openrouter.ai/api/v1",
            }
            base_url = default_urls.get(provider, "https://api.openai.com/v1")

        logger.info(f"Usando LLM: {provider} (modelo: {settings.llm_model})")
        return OpenAICompatLLM(
            base_url=base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            timeout_s=settings.llm_timeout_s or 15.0,
            max_retries=settings.llm_max_retries or 1,
        )

    # Proveedor desconocido -> fallback a mock
    logger.warning(
        f"LLM_PROVIDER desconocido: '{settings.llm_provider}'. Se usará MockLLM."
    )
    return MockLLM()