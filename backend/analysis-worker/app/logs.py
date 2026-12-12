"""Registro sin credenciales."""

from __future__ import annotations

import logging
import re

# Hasta la última "@" de la palabra: también cubre claves que contienen "@" o "/" sin codificar.
_URL_CREDENTIALS = re.compile(r"(\b[a-z][a-z0-9+.-]*://)\S*@", re.IGNORECASE)


def redact(text: str) -> str:
    """Quita usuario y clave de las URL: ``amqp://u:p@host`` pasa a ``amqp://***@host``."""
    return _URL_CREDENTIALS.sub(r"\1***@", text)


def describe_error(exc: BaseException) -> str:
    """Error en una línea, apto para el log.

    De un ValueError solo se da el tipo: al fallar el análisis de una URL, su mensaje puede contener un
    trozo suelto de la clave que ``redact`` no reconocería.
    """
    name = type(exc).__name__
    text = redact(str(exc))
    return name if isinstance(exc, ValueError) or not text else f"{name}: {text}"


class RedactingFormatter(logging.Formatter):
    """Última barrera: cubre también las trazas y los mensajes de las librerías."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))
