"""Verificador: comprueba que el texto generado por el LLM no alucine.

Qué verifica:
  1. Toda jugada citada con notación clara (Nf3, Bxf7+, O-O) viene del análisis del motor
     (o de la pregunta del usuario; jugadas legales que el usuario mencionó).
  2. El veredicto del texto no contradice la clasificación del motor.

Qué NO verifica (por falta de posiciones FEN):
  - Referencias a piezas y casillas
  - Tácticas específicas

Basado en tutor-experimental/app/verificador.py
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable


# Jugadas con forma de jugada: pieza + casilla, capturas, enroques, promociones.
# Las casillas sueltas (e4, d5) no entran aquí a propósito.
_PATTERN_MOVE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"O-O-O|O-O|0-0-0|0-0"
    r"[KQRBN][a-h]?[1-8]?x?[a-h][1-8]"
    r"[a-h]x[a-h][1-8](?:=[QRBN])?"
    r"[a-h][18]=[QRBN]"
    r")[+#]?(?![A-Za-z0-9])"
)

# Palabras que indican clasificación positiva/negativa
_POSITIVE_WORDS = (
    "excelente", "acert", "acertó", "muy bueno", "buena jugada",
    "correcto", "correcta", "preciso", "precisa"
)
_NEGATIVE_WORDS = ("error", "errores", "imprecis", "mala jugada", "equivoc", "pierde")
_CRITICAL_WORDS = ("blunder", "grave error", "desastre", "falló", "fallo grave")


@dataclass
class VerificationResult:
    """Resultado de la verificación del texto generado."""

    ok: bool
    problems: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)

    @property
    def has_falsehood(self) -> bool:
        """True si hay problemas serios que indican una alucinación."""
        return any(t in ("invalid_move", "veredict_mismatch") for t in self.types)


def normalize_san(san: str) -> str:
    """Normaliza notación SAN para comparación."""
    san = san.replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    return san.rstrip("+#!?")


def extract_moves_mentioned(text: str) -> list[str]:
    """Extrae jugadas mencionadas en el texto (normalizadas)."""
    return [normalize_san(m.group(0)) for m in _PATTERN_MOVE.finditer(text)]


def verify_explanation(
    text: str,
    summary: dict,
    moves: list[dict],
    classification: str,
    moves_allowed: Iterable[str] = (),
) -> VerificationResult:
    """Verifica que una explicación sea coherente con el análisis del motor.

    Args:
        text: Texto generado por el LLM
        summary: Summary del análisis con métricas por color
        moves: Lista de jugadas del informe (jugadas del usuario)
        classification: Clasificación del motor (excelente, buena, etc.)
        moves_allowed: Jugadas que el usuario mencionó en su pregunta (también válidas)

    Returns:
        VerificationResult con problemas encontrados
    """
    problems: list[str] = []
    types: list[str] = []

    # Construir conjunto de jugadas válidas del análisis
    valid_moves = set()

    # Jugadas del usuario por jugada (de movimientos del informe)
    for move in moves:
        san = move.get("san", "") or ""
        if san:
            valid_moves.add(normalize_san(san))

    # Jugadas citadas en el texto
    mentioned = extract_moves_mentioned(text)

    # Verificar jugadas citadas
    for san in mentioned:
        if normalize_san(san) in valid_moves:
            continue

        # Verificar si es una jugada legal del usuario
        allowed_keys = {normalize_san(m) for m in moves_allowed}
        if normalize_san(san) in allowed_keys:
            # Para este caso, aceptar jugadas del usuario
            continue

        problem = (
            f"Cita la jugada '{san}', que no aparece en el análisis del motor. "
            f"Solo cita jugadas analizadas por el motor o legales que el usuario preguntó."
        )
        problems.append(problem)
        types.append("invalid_move")

    # Verificar veredicto vs clasificación
    text_lower = text.lower()

    is_positive = any(w in text_lower for w in _POSITIVE_WORDS)
    is_negative = any(w in text_lower for w in _NEGATIVE_WORDS)
    is_critical = any(w in text_lower for w in _CRITICAL_WORDS)

    if classification in ("imprecision", "error", "blunder"):
        # Debería haber algún término negativo
        if is_positive and not is_negative and not is_critical:
            problem = (
                f"Presenta como buena una jugada que el motor clasificó como {classification}. "
                f"La explicación debe reflejar que fue una jugada problemática."
            )
            problems.append(problem)
            types.append("veredict_mismatch")

    elif classification in ("excelente", "buena"):
        # Debería haber algún término positivo
        if is_negative or is_critical:
            problem = (
                f"Presenta como grave una jugada que el motor clasificó como {classification}. "
                f"La explicación debe destacar las fortalezas de la jugada."
            )
            problems.append(problem)
            types.append("veredict_mismatch")

    return VerificationResult(
        ok=len(problems) == 0,
        problems=problems,
        types=types,
    )