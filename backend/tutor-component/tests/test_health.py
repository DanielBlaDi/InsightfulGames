"""Salud del servicio, índices y errores de la base de datos."""

from __future__ import annotations

import asyncio

import httpx
from mongomock_motor import AsyncMongoMockClient
from pymongo.errors import ServerSelectionTimeoutError

from app.repository import AnalysisRepository
from main import create_app
from tests.conftest import FakePublisher, build_settings
from tests.helpers import post_analysis


async def test_health_ok(tutor):
    response = await tutor.http.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_health_falla_si_falta_el_indice_unico(tutor):
    await tutor.repository.collection.drop_index("uq_analyses_key")

    response = await tutor.http.get("/health")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICES_UNAVAILABLE"


async def test_los_indices_incluyen_participant_ids(tutor):
    indexes = await tutor.repository.collection.index_information()

    assert indexes["uq_analyses_key"]["unique"] is True
    assert indexes["ix_analyses_participant_ids"]["key"] == [("participantIds", 1)]


async def test_health_falla_si_mongo_no_responde(tutor, monkeypatch):
    async def unhealthy():
        return False

    monkeypatch.setattr(tutor.repository, "healthy", unhealthy)

    response = await tutor.http.get("/health")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICES_UNAVAILABLE"


async def test_mongo_caido_devuelve_503_en_la_api(tutor, monkeypatch):
    async def boom(*_args, **_kwargs):
        raise ServerSelectionTimeoutError("sin conexión a Mongo")

    monkeypatch.setattr(tutor.repository, "find_by_key", boom)

    response = await post_analysis(tutor)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICES_UNAVAILABLE"


async def test_openapi_se_genera_sin_errores(tutor):
    response = await tutor.http.get("/openapi.json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/internal/tutor/analyses" in paths
    assert "/internal/tutor/analyses/{analysis_id}/result" in paths
    assert "/internal/tutor/analyses/{analysis_id}/game-ref" in paths
    assert "/internal/tutor/users/{user_id}/game-ids" in paths
    assert "/internal/tutor/users/{user_id}/erase" in paths


async def test_se_recupera_si_mongo_tarda_en_estar_disponible(monkeypatch):
    """Mongo no responde al arrancar: /health da 503 y pasa a 200 sin reiniciar."""
    mongo = AsyncMongoMockClient()
    mongo.close = lambda: None
    real_ensure = AnalysisRepository.ensure_indexes
    attempts = 0

    async def slow_mongo(self):
        nonlocal attempts
        attempts += 1
        if attempts <= 8:  # más que los 5 intentos que antes agotaban la recuperación
            raise ServerSelectionTimeoutError("sin conexión a Mongo")
        await real_ensure(self)

    async def no_wait(_delay, _sleep=asyncio.sleep):
        await _sleep(0.01)

    monkeypatch.setattr("main.create_mongo_client", lambda _url: mongo)
    monkeypatch.setattr(AnalysisRepository, "ensure_indexes", slow_mongo)
    monkeypatch.setattr("main.asyncio.sleep", no_wait)

    app = create_app(build_settings(), publisher=FakePublisher())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://tutor"
        ) as http:
            assert (await http.get("/health")).status_code == 503
            for _ in range(100):
                await asyncio.sleep(0.01)
                response = await http.get("/health")
                if response.status_code == 200:
                    break
            assert response.status_code == 200
    assert attempts == 9


async def test_se_puede_apagar_mientras_espera_a_mongo(monkeypatch):
    async def down(_self):
        raise ServerSelectionTimeoutError("sin conexión a Mongo")

    monkeypatch.setattr(AnalysisRepository, "ensure_indexes", down)
    app = create_app(build_settings(), publisher=FakePublisher())

    async with asyncio.timeout(5):
        async with app.router.lifespan_context(app):
            pass
