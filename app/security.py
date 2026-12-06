"""Акторы внутреннего API: сервисный токен, токены сотрудников, роли и аудит.

Права даёт только токен:

* ``X-Admin-Token`` — сервисный токен (им ходит публичный бот), роль ``service``;
* ``X-Api-Token`` — токен человека из ``api_tokens``, роль ``owner`` или ``staff``.

``X-Actor-Tg-Id`` — только авторство для ``audit_log``: он никогда не меняет
роль и не повышает прав. Без токена — 401, при нехватке прав — 403 (с аудитом
отказа), неизвестный или отозванный токен — 401.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.config import settings
from app.db import get_session

ROLE_SERVICE = "service"
ROLE_OWNER = "owner"
ROLE_STAFF = "staff"
HUMAN_ROLES = (ROLE_STAFF, ROLE_OWNER)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def hash_token(value: str) -> str:
    """SHA-256 токена: в БД лежит только он, открытый токен не хранится."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Actor:
    """Кто вызывает API: роль из токена, авторство — отдельно.

    ``tg_id`` — авторство (``X-Actor-Tg-Id`` либо tg_id владельца токена),
    ``staff_id`` — к кому привязан токен, ``label`` — подпись токена для разбора
    аудита. Права определяются только ``role``.
    """

    role: str
    tg_id: int | None = None
    staff_id: int | None = None
    token_id: int | None = None
    label: str | None = None

    def allows(self, minimum: str) -> bool:
        """Сервисный токен сохраняет полный доступ текущего API (им ходит бот),
        owner — надмножество staff, staff — только свои разделы."""
        if self.role in (ROLE_SERVICE, ROLE_OWNER):
            return True
        return minimum == ROLE_STAFF


def _parse_actor_tg(value: str | None) -> int | None:
    """Заголовок авторства: пустой — автора нет, не число — 400."""
    if value is None or not value.strip():
        return None
    try:
        return int(value.strip())
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Actor-Tg-Id должен быть числом (tg_id)",
        ) from None


def _api_unconfigured() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="ADMIN_API_TOKEN не задан в окружении",
    )


async def current_actor(
    session: SessionDep,
    x_admin_token: Annotated[str | None, Header(alias="X-Admin-Token")] = None,
    x_api_token: Annotated[str | None, Header(alias="X-Api-Token")] = None,
    x_actor_tg_id: Annotated[str | None, Header(alias="X-Actor-Tg-Id")] = None,
) -> Actor:
    """FastAPI-зависимость: разбирает токен и отдаёт актора запроса."""
    actor_tg = _parse_actor_tg(x_actor_tg_id)

    if x_admin_token:
        expected = settings.admin_api_token
        if not expected:
            raise _api_unconfigured()
        if not secrets.compare_digest(x_admin_token, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="неверный X-Admin-Token",
            )
        return Actor(role=ROLE_SERVICE, tg_id=actor_tg)

    if x_api_token:
        token = await session.scalar(
            select(models.ApiToken).where(
                models.ApiToken.token_sha256 == hash_token(x_api_token)
            )
        )
        if token is None or token.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="неизвестный или отозванный токен",
            )
        staff: models.Staff | None = None
        if token.staff_id is not None:
            staff = await session.get(models.Staff, token.staff_id)
            if staff is None or not staff.active:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="доступ сотрудника отозван",
                )
        # Авторство: заголовок важнее привязки токена, но прав не даёт.
        return Actor(
            role=token.role,
            tg_id=actor_tg if actor_tg is not None else token.staff_id,
            staff_id=token.staff_id,
            token_id=token.id,
            label=token.label,
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="нужен заголовок X-Admin-Token или X-Api-Token",
    )


async def audit(
    session: AsyncSession,
    actor: Actor,
    *,
    action: str,
    object_type: str,
    object_id: int | str | None = None,
    payload: dict[str, Any] | None = None,
) -> models.AuditLog:
    """Пишет строку аудита в текущую транзакцию (коммитит вызывающий роутер)."""
    row = models.AuditLog(
        actor_tg_id=actor.tg_id,
        role=actor.role,
        action=action,
        object_type=object_type,
        object_id=None if object_id is None else str(object_id),
        payload=payload or {},
    )
    session.add(row)
    await session.flush()
    return row


async def _record_denied(
    session: AsyncSession, actor: Actor, minimum: str, request: Request
) -> None:
    """Отказ в правах тоже попадает в аудит: кто и куда не смог."""
    session.add(
        models.AuditLog(
            at=datetime.now(UTC),
            actor_tg_id=actor.tg_id,
            role=actor.role,
            action="access.denied",
            object_type="endpoint",
            object_id=f"{request.method} {request.url.path}",
            payload={
                "min_role": minimum,
                "staff_id": actor.staff_id,
                "token_id": actor.token_id,
                "token_label": actor.label,
            },
        )
    )
    await session.commit()


def require(minimum: str):  # noqa: ANN201 — фабрика FastAPI-зависимости
    """Фабрика зависимости: нужна роль ``minimum`` или выше.

    ``service`` и ``owner`` проходят любые проверки, ``staff`` — только
    staff-разделы. Отказ пишется в audit_log и возвращает 403 с текстом.
    """

    async def dependency(
        request: Request,
        session: SessionDep,
        actor: Annotated[Actor, Depends(current_actor)],
    ) -> Actor:
        if not actor.allows(minimum):
            await _record_denied(session, actor, minimum, request)
            needed = (
                f"роль «{minimum}»"
                if minimum == ROLE_OWNER
                else f"роль «{minimum}» или «{ROLE_OWNER}»"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"роль «{actor.role}» не имеет доступа к "
                    f"{request.method} {request.url.path}: нужна {needed}"
                ),
            )
        return actor

    return dependency
