"""Общие фикстуры тестов: админ-токен, HTTP-клиент, сессия, уборка данных."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.tokens import ensure_staff, issue_token

ADMIN_TOKEN = "pytest-admin-token"
TITLE_PREFIX = "pytest-"
TEST_TG_FLOOR = 700_000_000_000
TEST_CHAT_CEILING = -1_000_000_000_000


@pytest.fixture(autouse=True)
def _admin_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Тесты не зависят от значения ADMIN_API_TOKEN в окружении."""
    monkeypatch.setattr(settings, "admin_api_token", ADMIN_TOKEN)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as db_session:
        yield db_session


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"X-Admin-Token": ADMIN_TOKEN},
    ) as http_client:
        yield http_client


@pytest.fixture(autouse=True)
async def _cleanup(session: AsyncSession) -> AsyncIterator[None]:
    """Убирает всё, что тесты создали: события pytest-*, тестовые цели и игроков."""
    # Аудит пишется на каждый мутирующий вызов: запоминаем границу, чтобы снять
    # только строки этого теста и не тронуть живые записи бота.
    audit_baseline = int(
        await session.scalar(select(func.coalesce(func.max(models.AuditLog.id), 0))) or 0
    )
    media_baseline = int(
        await session.scalar(select(func.coalesce(func.max(models.Media.id), 0))) or 0
    )
    yield
    await session.rollback()
    event_ids = list(
        (
            await session.execute(
                select(models.Event.id).where(models.Event.title.like(f"{TITLE_PREFIX}%"))
            )
        ).scalars()
    )
    player_ids: list[int] = []
    if event_ids:
        player_ids = [
            pid
            for pid in (
                await session.execute(
                    select(models.Registration.player_id).where(
                        models.Registration.event_id.in_(event_ids),
                        models.Registration.player_id.is_not(None),
                    )
                )
            ).scalars()
            if pid is not None
        ]
        await session.execute(delete(models.Outbox).where(models.Outbox.event_id.in_(event_ids)))
        await session.execute(
            delete(models.Publication).where(models.Publication.event_id.in_(event_ids))
        )
        await session.execute(
            delete(models.Registration).where(models.Registration.event_id.in_(event_ids))
        )
        await session.execute(delete(models.Event).where(models.Event.id.in_(event_ids)))
    extra_players = list(
        (
            await session.execute(
                select(models.Player.id).where(
                    (models.Player.tg_id >= TEST_TG_FLOOR)
                    | (models.Player.nick_slug.like("pytest%"))
                )
            )
        ).scalars()
    )
    all_players = sorted(set(player_ids) | set(extra_players))
    if all_players:
        # Игрок без регистраций удаляется; живые игроки вне pytest-событий
        # остаются: иначе ON DELETE SET NULL уронил бы CHECK анонима.
        busy = select(models.Registration.id).where(
            models.Registration.player_id == models.Player.id
        )
        await session.execute(
            delete(models.Player).where(
                models.Player.id.in_(all_players), ~busy.exists()
            )
        )
    # Контент-посты тестов: их строки не привязаны к событиям, поэтому снимаем
    # их по тестовым целям до удаления самих целей (outbox.target_id — без FK).
    test_target_ids = list(
        (
            await session.execute(
                select(models.Target.id).where(
                    models.Target.title.like(f"{TITLE_PREFIX}%")
                )
            )
        ).scalars()
    )
    if test_target_ids:
        await session.execute(
            delete(models.Outbox).where(models.Outbox.target_id.in_(test_target_ids))
        )
        await session.execute(
            delete(models.ContentPost).where(
                models.ContentPost.target_id.in_(test_target_ids)
            )
        )
        await session.execute(
            delete(models.Publication).where(
                models.Publication.target_id.in_(test_target_ids)
            )
        )
    await session.execute(
        # Только цели, созданные тестами (create_target ставит префикс pytest-):
        # реальные каналы не должны удаляться прогоном pytest.
        delete(models.Target).where(models.Target.title.like(f"{TITLE_PREFIX}%"))
    )
    # Роли, заведённые тестами: slug транслитерируется из title с тем же префиксом.
    await session.execute(
        delete(models.Role).where(
            models.Role.slug.like("pytest%")
            | models.Role.title.like(f"{TITLE_PREFIX}%")
        )
    )
    # Акторы: токены и сотрудники тестового диапазона, затем их аудит.
    test_staff_ids = select(models.Staff.tg_id).where(
        models.Staff.tg_id >= TEST_TG_FLOOR
    )
    await session.execute(
        delete(models.ApiToken).where(
            models.ApiToken.label.like(f"{TITLE_PREFIX}%")
            | models.ApiToken.staff_id.in_(test_staff_ids)
        )
    )
    await session.execute(
        delete(models.Staff).where(models.Staff.tg_id >= TEST_TG_FLOOR)
    )
    await session.execute(delete(models.AuditLog).where(models.AuditLog.id > audit_baseline))
    # Медиа тестов: строки, созданные за прогон и уже никем не используемые
    # (ссылки событий и постов сняты выше). Файлы лежат в tmp_path и уходят сами.
    await session.execute(
        delete(models.Media).where(
            models.Media.id > media_baseline,
            ~select(models.Event.id)
            .where(models.Event.cover_media_id == models.Media.id)
            .exists(),
            ~select(models.ContentPost.id)
            .where(models.ContentPost.cover_media_id == models.Media.id)
            .exists(),
        )
    )
    await session.commit()


def unique_title() -> str:
    return f"{TITLE_PREFIX}{uuid.uuid4().hex[:12]}"


def unique_tg_id() -> int:
    return TEST_TG_FLOOR + uuid.uuid4().int % 1_000_000_000


def unique_nick(prefix: str = "pytest") -> str:
    """Ник, свободный от живых данных канала: slug уникален в пределах прогона."""
    return f"{prefix}{uuid.uuid4().hex[:6]}"


def unique_chat_id() -> int:
    return TEST_CHAT_CEILING - uuid.uuid4().int % 1_000_000_000


async def create_event(client: httpx.AsyncClient, **overrides: Any) -> dict[str, Any]:
    """Создаёт событие через API и возвращает его JSON."""
    payload: dict[str, Any] = {
        "title": unique_title(),
        "kind": "game_day",
        "format": "sport",
        "starts_at": (datetime.now(UTC) + timedelta(days=3)).isoformat(),
        "venue": "Клуб на Тестовой",
        "host_name": "Ведущий",
        "capacity": 12,
    }
    payload.update(overrides)
    response = await client.post("/api/events", json=payload)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def create_target(client: httpx.AsyncClient, **overrides: Any) -> dict[str, Any]:
    """Создаёт цель публикации через API."""
    payload: dict[str, Any] = {
        "chat_id": unique_chat_id(),
        "type": "group",
        "title": f"{TITLE_PREFIX}цель",
    }
    payload.update(overrides)
    response = await client.post("/api/targets", json=payload)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def register(
    client: httpx.AsyncClient, event_id: int, **payload: Any
) -> httpx.Response:
    return await client.post(f"/api/events/{event_id}/registrations", json=payload)


def make_client(**headers: str) -> httpx.AsyncClient:
    """Клиент без админ-заголовка: нужен для проверок 401/403 и чужих токенов."""
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers=headers
    )


async def issue_test_token(
    session: AsyncSession,
    *,
    role: str = "staff",
    tg_id: int | None = None,
    label: str | None = None,
) -> tuple[str, models.ApiToken]:
    """Выпускает токен (при tg_id — и сотрудника) и возвращает открытое значение."""
    label = label or f"{TITLE_PREFIX}токен-{uuid.uuid4().hex[:8]}"
    if tg_id is not None:
        await ensure_staff(session, tg_id=tg_id, name=label, role=role)
    row, raw = await issue_token(session, role=role, label=label, staff_id=tg_id)
    await session.commit()
    return raw, row
