"""Pone en sys.path el paquete compartido `orchestration` (backend/gateway-shared), como en la imagen Docker."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway-shared"))


@pytest.fixture(autouse=True)
def stub_security_quota(monkeypatch):
    """Las suites de otros flujos simulan la admisión; test_security_quota usa el conector real."""
    from orchestration import rate_limit

    async def admit(*args):
        return None

    monkeypatch.setattr(rate_limit, "enforce", admit)
