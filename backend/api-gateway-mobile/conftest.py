"""Pone en sys.path el paquete compartido `orchestration` (Backend/gateway-shared), como en la imagen Docker."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway-shared"))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_circuit_breakers():
    """Cada prueba empieza con todos los circuitos cerrados (el registro es global por proceso)."""
    from orchestration import breaker

    breaker.configure()
    yield
    breaker.configure()
