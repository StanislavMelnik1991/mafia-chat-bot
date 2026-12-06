"""Тесты каркаса."""

import httpx
import pytest

from app import db
from app.main import app


async def _get_health() -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.get("/health")


async def test_health_ok() -> None:
    """Реальная БД доступна (в compose/CI поднимается сервис postgres)."""
    response = await _get_health()
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok"}


async def test_health_db_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Если БД недоступна — 503 и понятный ответ."""

    async def fake_check_db() -> bool:
        return False

    monkeypatch.setattr(db, "check_db", fake_check_db)
    response = await _get_health()
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "db": "error"}
