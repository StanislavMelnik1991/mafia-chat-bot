"""Акторы API: staff/owner токены, X-Actor-Tg-Id и аудит мутаций.

Проверяется контракт среза «акторы и аудит»:

* сервисный ``X-Admin-Token`` работает как раньше (роль service, actor NULL);
* staff может события/записи/партии, но не /api/targets → 403;
* owner может /api/targets;
* отозванный/неизвестный токен → 401, без заголовков → 401;
* ``X-Actor-Tg-Id`` пишется в аудит, но не повышает прав;
* в БД только SHA-256 токена, открытое значение живёт один ответ.
"""

import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.security import hash_token
from app.tokens import revoke_token
from tests.conftest import (
    create_event,
    issue_test_token,
    make_client,
    register,
    unique_chat_id,
    unique_nick,
    unique_tg_id,
)


async def _last_audit(
    session: AsyncSession, *, action: str, actor_tg_id: int | None
) -> models.AuditLog | None:
    stmt = (
        select(models.AuditLog)
        .where(
            models.AuditLog.action == action,
            models.AuditLog.actor_tg_id.is_(None)
            if actor_tg_id is None
            else models.AuditLog.actor_tg_id == actor_tg_id,
        )
        .order_by(models.AuditLog.id.desc())
        .limit(1)
    )
    return await session.scalar(stmt)


# --------------------------------------------------------------------------- #
# Сервисный токен: поведение прежнее
# --------------------------------------------------------------------------- #


async def test_service_token_still_works_without_actor(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    response = await client.post(
        "/api/targets",
        json={"chat_id": unique_chat_id(), "type": "group", "title": "pytest-цель"},
    )
    assert response.status_code == 201, response.text
    row = await _last_audit(session, action="create", actor_tg_id=None)
    assert row is not None
    assert row.role == "service"
    assert row.object_type == "target"


# --------------------------------------------------------------------------- #
# 401: нет токена, неизвестный, отозванный
# --------------------------------------------------------------------------- #


async def test_no_headers_is_401() -> None:
    async with make_client() as client:
        response = await client.get("/api/targets")
    assert response.status_code == 401
    assert "X-Admin-Token" in response.json()["detail"]


async def test_unknown_api_token_is_401() -> None:
    async with make_client(**{"X-Api-Token": "mafia_" + uuid.uuid4().hex}) as client:
        response = await client.get("/api/events")
    assert response.status_code == 401
    assert "неизвестный или отозванный" in response.json()["detail"]


async def test_actor_header_without_token_is_401() -> None:
    async with make_client(**{"X-Actor-Tg-Id": "123"}) as client:
        response = await client.get("/api/events")
    assert response.status_code == 401


async def test_revoked_token_is_401(session: AsyncSession) -> None:
    token, row = await issue_test_token(session, role="staff")
    await revoke_token(session, row.id)
    await session.commit()
    async with make_client(**{"X-Api-Token": token}) as client:
        response = await client.get("/api/events")
    assert response.status_code == 401
    assert "неизвестный или отозванный" in response.json()["detail"]


async def test_inactive_staff_token_is_401(session: AsyncSession) -> None:
    staff_tg = unique_tg_id()
    token, _row = await issue_test_token(session, role="staff", tg_id=staff_tg)
    staff = await session.get(models.Staff, staff_tg)
    assert staff is not None
    staff.active = False
    await session.commit()
    async with make_client(**{"X-Api-Token": token}) as client:
        response = await client.get("/api/events")
    assert response.status_code == 401
    assert "отозван" in response.json()["detail"]


# --------------------------------------------------------------------------- #
# Матрица прав: staff vs owner
# --------------------------------------------------------------------------- #


async def test_staff_creates_event_201(session: AsyncSession) -> None:
    staff_tg = unique_tg_id()
    token, _row = await issue_test_token(session, role="staff", tg_id=staff_tg)
    async with make_client(**{"X-Api-Token": token}) as client:
        event = await create_event(client)
    assert event["id"] > 0
    audit_row = await _last_audit(session, action="create", actor_tg_id=staff_tg)
    assert audit_row is not None
    assert audit_row.role == "staff"
    assert audit_row.object_type == "event"
    assert audit_row.object_id == str(event["id"])


async def test_staff_cannot_create_target_403_and_is_audited(
    session: AsyncSession,
) -> None:
    staff_tg = unique_tg_id()
    token, _row = await issue_test_token(session, role="staff", tg_id=staff_tg)
    chat_id = unique_chat_id()
    async with make_client(**{"X-Api-Token": token}) as client:
        response = await client.post(
            "/api/targets", json={"chat_id": chat_id, "type": "group", "title": "pytest-x"}
        )
    assert response.status_code == 403, response.text
    assert "нужна роль" in response.json()["detail"]

    denied = await _last_audit(session, action="access.denied", actor_tg_id=staff_tg)
    assert denied is not None
    assert denied.role == "staff"
    assert denied.payload["min_role"] == "owner"

    created = await session.scalar(
        select(models.Target.id).where(models.Target.chat_id == chat_id)
    )
    assert created is None


async def test_owner_creates_target_201(session: AsyncSession) -> None:
    owner_tg = unique_tg_id()
    token, _row = await issue_test_token(session, role="owner", tg_id=owner_tg)
    chat_id = unique_chat_id()
    async with make_client(**{"X-Api-Token": token}) as client:
        response = await client.post(
            "/api/targets", json={"chat_id": chat_id, "type": "group", "title": "pytest-цель"}
        )
        listed = await client.get("/api/targets")
    assert response.status_code == 201, response.text
    assert listed.status_code == 200
    assert any(item["chat_id"] == chat_id for item in listed.json())

    row = await _last_audit(session, action="create", actor_tg_id=owner_tg)
    assert row is not None
    assert row.role == "owner"
    assert row.object_type == "target"


async def test_staff_runs_accounting_but_not_staff_admin(session: AsyncSession) -> None:
    staff_tg = unique_tg_id()
    token, _row = await issue_test_token(session, role="staff", tg_id=staff_tg)
    async with make_client(**{"X-Api-Token": token}) as client:
        event = await create_event(client)
        reg = await register(
            client,
            event["id"],
            player={"tg_id": unique_tg_id(), "nick": unique_nick()},
            source="admin",
        )
        assert reg.status_code == 201, reg.text
        game = await client.post(
            f"/api/events/{event['id']}/games", json={"seats_count": 10}
        )
        assert game.status_code == 201, game.text
        results = await client.put(
            f"/api/games/{game.json()['id']}/results",
            json=[
                {
                    "registration_id": reg.json()["id"],
                    "role_slug": "mirnyi",
                    "team_result": "win",
                    "points_win": 5,
                }
            ],
        )
        assert results.status_code == 200, results.text

        staff_list = await client.get("/api/staff")
        tokens = await client.post(
            "/api/tokens", json={"role": "staff", "label": "pytest-ина"}
        )
    assert staff_list.status_code == 403
    assert tokens.status_code == 403


# --------------------------------------------------------------------------- #
# X-Actor-Tg-Id: авторство без прав
# --------------------------------------------------------------------------- #


async def test_actor_header_does_not_grant_rights_and_is_audited(
    session: AsyncSession,
) -> None:
    """staff-токен + чужой tg_id на /api/targets → 403, но автор записан."""
    staff_tg = unique_tg_id()
    foreign_tg = unique_tg_id()
    token, _row = await issue_test_token(session, role="staff", tg_id=staff_tg)
    chat_id = unique_chat_id()
    async with make_client(
        **{"X-Api-Token": token, "X-Actor-Tg-Id": str(foreign_tg)}
    ) as client:
        response = await client.post(
            "/api/targets", json={"chat_id": chat_id, "type": "group", "title": "pytest-x"}
        )
    assert response.status_code == 403, response.text

    denied = await _last_audit(session, action="access.denied", actor_tg_id=foreign_tg)
    assert denied is not None
    assert denied.role == "staff"
    assert denied.payload["staff_id"] == staff_tg
    assert "X-Api-Token" not in str(denied.payload)
    assert token not in str(denied.payload)


async def test_actor_header_is_written_as_author_of_mutation(
    session: AsyncSession,
) -> None:
    """Токен без привязки + автор в заголовке: в аудите автор, в правах staff."""
    author_tg = unique_tg_id()
    token, _row = await issue_test_token(session, role="staff")
    async with make_client(
        **{"X-Api-Token": token, "X-Actor-Tg-Id": str(author_tg)}
    ) as client:
        event = await create_event(client)
    row = await _last_audit(session, action="create", actor_tg_id=author_tg)
    assert row is not None
    assert row.role == "staff"
    assert row.object_id == str(event["id"])


async def test_bad_actor_header_is_400(session: AsyncSession) -> None:
    token, _row = await issue_test_token(session, role="staff")
    async with make_client(
        **{"X-Api-Token": token, "X-Actor-Tg-Id": "not-a-number"}
    ) as client:
        response = await client.get("/api/events")
    assert response.status_code == 400


# --------------------------------------------------------------------------- #
# Токены: секрет не хранится, управление только owner
# --------------------------------------------------------------------------- #


async def test_token_secret_is_stored_as_hash_only(session: AsyncSession) -> None:
    token, row = await issue_test_token(session, role="staff")
    assert row.token_sha256 == hash_token(token)
    assert token not in row.token_sha256
    owner_token, _ = await issue_test_token(session, role="owner")
    async with make_client(**{"X-Api-Token": owner_token}) as client:
        response = await client.get("/api/tokens")
    assert response.status_code == 200
    items = response.json()
    assert items
    for item in items:
        assert "token" not in item
        assert "token_sha256" not in item


async def test_owner_manages_staff_and_tokens(session: AsyncSession) -> None:
    owner_token, _ = await issue_test_token(session, role="owner")
    new_tg = unique_tg_id()
    async with make_client(**{"X-Api-Token": owner_token}) as client:
        created = await client.post(
            "/api/staff", json={"tg_id": new_tg, "name": "Ира", "role": "staff"}
        )
        assert created.status_code == 201, created.text
        issued = await client.post(
            "/api/tokens",
            json={"role": "staff", "label": "пytest-Ира", "staff_id": new_tg},
        )
        assert issued.status_code == 201, issued.text
        token_body = issued.json()
        assert token_body["token"]
        assert token_body["staff_id"] == new_tg

        patched = await client.patch(f"/api/staff/{new_tg}", json={"name": "Ирина"})
        assert patched.status_code == 200
        assert patched.json()["name"] == "Ирина"

    async with make_client(**{"X-Api-Token": token_body["token"]}) as staff_client:
        event = await create_event(staff_client)
        assert event["id"] > 0

    async with make_client(**{"X-Api-Token": owner_token}) as client:
        revoked = await client.delete(f"/api/tokens/{token_body['id']}")
    assert revoked.status_code == 200
    assert revoked.json()["revoked_at"] is not None

    async with make_client(**{"X-Api-Token": token_body["token"]}) as staff_client:
        after = await staff_client.get("/api/events")
    assert after.status_code == 401


@pytest.mark.parametrize("role", ["owner", "staff"])
async def test_token_role_comes_from_db(session: AsyncSession, role: str) -> None:
    """Права — из api_tokens.role, а не из заголовков."""
    token, row = await issue_test_token(session, role=role)
    async with make_client(
        **{"X-Api-Token": token, "X-Actor-Tg-Id": str(unique_tg_id())}
    ) as client:
        response = await client.get("/api/targets")
    assert row.role == role
    assert response.status_code == (200 if role == "owner" else 403)
