"""Configuración del Tutor leída del entorno"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# Valor anónimo definido por el contrato del prototipo 2 para reemplazar un userId borrado.
ANONYMOUS_USER_ID = "00000000-0000-0000-0000-000000000000"

# Nombres de mensajería fijados por el contrato del prototipo 2
TUTOR_EVENTS_EXCHANGE = "tutor.events"
ANALYSIS_REQUESTED_ROUTING_KEY = "tutor.analysis.requested"


def _text_env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} debe ser un entero, se recibió {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    """Variables de entorno del Tutor.

    La profundidad por defecto y el tope se leen solo aquí: el Analysis Worker
    ejecuta la profundidad que llega en el evento.
    """

    port: int = 8085
    mongo_analysis_url: str = "mongodb://localhost:27017"
    mongo_analysis_database: str = "insightful_analysis"
    rabbitmq_url: str = "amqp://guest:guest@rabbitmq:5672/"
    engine_version: str = "stockfish-15.1"
    analysis_depth_default: int = 15
    analysis_depth_max: int = 18
    # Reactivaciones permitidas por análisis fallido. 0 desactiva la
    # reactivación: retryable siempre será false.
    analysis_max_reactivations: int = 3
    log_level: str = "INFO"
    exchange: str = TUTOR_EVENTS_EXCHANGE
    routing_key: str = ANALYSIS_REQUESTED_ROUTING_KEY
    # Tiempo máximo para conectar y publicar en RabbitMQ. No es una variable
    # del contrato: la publicación nunca debe retrasar la respuesta al usuario.
    rabbitmq_timeout: float = field(default=5.0)

    # --- LLM Configuration (LLM provider y credentials) ---
    # Proveedor LLM: mock, openai_compat, gemini, openai
    llm_provider: str = "mock"
    # URL base del proveedor (OpenAI, Gemini-compatible, etc.)
    llm_base_url: str = ""
    # API key del proveedor
    llm_api_key: str = ""
    # Modelo a usar (gpt-4o-mini, gemini-2.5-flash, etc.)
    llm_model: str = ""
    # Timeout de conexión en segundos
    llm_timeout_s: int = 15
    # Reintentos para errores transitorios
    llm_max_retries: int = 1

    @classmethod
    def from_env(cls) -> "Settings":
        depth_max = _int_env("ANALYSIS_DEPTH_MAX", 18)
        depth_default = _int_env("ANALYSIS_DEPTH_DEFAULT", 15)
        if depth_max < 1:
            raise ValueError("ANALYSIS_DEPTH_MAX debe ser mayor o igual a 1")
        if not 1 <= depth_default <= depth_max:
            raise ValueError(
                "ANALYSIS_DEPTH_DEFAULT debe estar entre 1 y ANALYSIS_DEPTH_MAX"
            )

        max_reactivations = _int_env("ANALYSIS_MAX_REACTIVATIONS", 3)
        if max_reactivations < 0:
            raise ValueError("ANALYSIS_MAX_REACTIVATIONS debe ser mayor o igual a 0")

        port = _int_env("PORT", 8085)
        if not 1 <= port <= 65535:
            raise ValueError("PORT debe ser un puerto válido")

        # LLM configuration
        llm_provider = _text_env("LLM_PROVIDER", "mock")
        llm_base_url = _text_env("LLM_BASE_URL", "")
        llm_api_key = _text_env("LLM_API_KEY", "")
        llm_model = _text_env("LLM_MODEL", "")
        llm_timeout_s = _int_env("LLM_TIMEOUT_S", 15)
        llm_max_retries = _int_env("LLM_MAX_RETRIES", 1)

        return cls(
            port=port,
            mongo_analysis_url=_text_env(
                "MONGO_ANALYSIS_URL", "mongodb://localhost:27017"
            ),
            mongo_analysis_database=_text_env(
                "MONGO_ANALYSIS_DATABASE", "insightful_analysis"
            ),
            rabbitmq_url=_text_env(
                "RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/"
            ),
            engine_version=_text_env("ENGINE_VERSION", "stockfish-15.1"),
            analysis_depth_default=depth_default,
            analysis_depth_max=depth_max,
            analysis_max_reactivations=max_reactivations,
            llm_provider=llm_provider,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            llm_model=llm_model,
            llm_timeout_s=llm_timeout_s,
            llm_max_retries=llm_max_retries,
            log_level=_text_env("LOG_LEVEL", "INFO").upper(),
        )
