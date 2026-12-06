"""Внутренний HTTP API среза A.

Авторизация — общий заголовок ``X-Admin-Token`` (см. app/security.py).
Все роуты ниже доступны только с ним.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, services
from app.db import get_session
from app.schemas import (
    EventCreate,
    EventDetail,
    EventOut,
    OutboxDoneIn,
    OutboxFailIn,
    OutboxOut,
    ParticipantsOut,
    PublicationOut,
    PublishIn,
    PublishOut,
    RegistrationIn,
    RegistrationOut,
    RegistrationPatchIn,
    TargetCreate,
    TargetOut,
)
from app.security import require_admin

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


def _as_http(exc: services.DomainError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _registration_out(
    reg: models.Registration, player: models.Player | None
) -> RegistrationOut:
    return RegistrationOut(
        id=reg.id,
        event_id=reg.event_id,
        player_id=reg.player_id,
        kind=services.registration_kind(reg, player),
        is_anonymous=reg.is_anonymous,
        display=services.display_name(reg, player),
        anon_seq=reg.anon_seq,
        status=reg.status,
        source=reg.source,
        seat_no=reg.seat_no,
        table_no=reg.table_no or 1,
        arrival_time=reg.arrival_time,
        created_at=reg.created_at,
    )


@router.post("/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(data: EventCreate, session: SessionDep) -> models.Event:
    """Создать событие. Валидация: starts_at в будущем, capacity > 0."""
    event = await services.create_event(session, data)
    await session.commit()
    return event


@router.get("/events/{event_id}", response_model=EventDetail)
async def get_event(event_id: int, session: SessionDep) -> EventDetail:
    """Событие вместе со строками публикаций (какой пост куда уже создан)."""
    try:
        event = await services.get_event(session, event_id)
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    publications = await services.publications_of(session, event.id)
    base = EventOut.model_validate(event)
    return EventDetail(
        **base.model_dump(),
        publications=[PublicationOut.model_validate(p) for p in publications],
    )


@router.post(
    "/events/{event_id}/publish",
    response_model=PublishOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def publish_event(
    event_id: int, data: PublishIn, session: SessionDep
) -> PublishOut:
    """Очередь: анонс + список участников; событие переходит в published."""
    try:
        event = await services.get_event(session, event_id)
        publications, outbox_rows = await services.publish_event(
            session, event, data.target_id
        )
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await session.commit()
    return PublishOut(
        event_id=event.id,
        target_id=data.target_id,
        status=event.status,
        publications=[PublicationOut.model_validate(p) for p in publications],
        outbox=[OutboxOut.model_validate(o) for o in outbox_rows],
    )


@router.post(
    "/events/{event_id}/registrations",
    response_model=RegistrationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_registration(
    event_id: int,
    data: RegistrationIn,
    session: SessionDep,
    response: Response,
) -> RegistrationOut:
    """Записать участника: registered / guest / anonymous.

    Повторная запись того же tg_id на то же событие идемпотентна: 200, без дубля.
    """
    try:
        event = await services.get_event(session, event_id)
        reg, created = await services.register(session, event, data)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    except Exception:
        await session.rollback()
        raise
    player = await session.get(models.Player, reg.player_id) if reg.player_id else None
    payload = _registration_out(reg, player)
    await session.commit()
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return payload


@router.patch(
    "/events/{event_id}/registrations/{registration_id}",
    response_model=RegistrationOut,
)
async def update_registration(
    event_id: int,
    registration_id: int,
    data: RegistrationPatchIn,
    session: SessionDep,
) -> RegistrationOut:
    """Уточнить стол и время прибытия: шаг «во сколько будете?» в боте."""
    try:
        event = await services.get_event(session, event_id)
        reg = await services.update_registration(
            session,
            event,
            registration_id,
            table_no=data.table_no,
            arrival_time=data.arrival_time,
        )
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    player = await session.get(models.Player, reg.player_id) if reg.player_id else None
    payload = _registration_out(reg, player)
    await session.commit()
    return payload


@router.delete(
    "/events/{event_id}/registrations/{registration_id}",
    response_model=RegistrationOut,
)
async def cancel_registration(
    event_id: int, registration_id: int, session: SessionDep
) -> RegistrationOut:
    """Отмена регистрации: статус cancelled, строка остаётся в истории."""
    try:
        event = await services.get_event(session, event_id)
        reg = await services.cancel_registration(session, event, registration_id)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    player = await session.get(models.Player, reg.player_id) if reg.player_id else None
    payload = _registration_out(reg, player)
    await session.commit()
    return payload


@router.get("/events/{event_id}/participants", response_model=ParticipantsOut)
async def list_participants(event_id: int, session: SessionDep) -> ParticipantsOut:
    """Игроки по created_at, затем гости, затем анонимы; + total."""
    try:
        event = await services.get_event(session, event_id)
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    items = await services.participants_view(session, event.id)
    return ParticipantsOut(
        total=len(items), items=[RegistrationOut(**item) for item in items]
    )


@router.get("/outbox/pending", response_model=list[OutboxOut])
async def list_pending(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[models.Outbox]:
    """Строки к отправке: status=pending и available_at <= now()."""
    return await services.pending_outbox(session, limit)


@router.post("/outbox/{outbox_id}/done", response_model=OutboxOut)
async def outbox_done(
    outbox_id: int, data: OutboxDoneIn, session: SessionDep
) -> models.Outbox:
    """Отметить строку отправленной (с необязательным message_id)."""
    try:
        row = await services.mark_sent(session, outbox_id, data.message_id)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await session.commit()
    return row


@router.post("/outbox/{outbox_id}/fail", response_model=OutboxOut)
async def outbox_fail(
    outbox_id: int, data: OutboxFailIn, session: SessionDep
) -> models.Outbox:
    """Отметить строку неуспешной и сохранить текст ошибки."""
    try:
        row = await services.mark_failed(session, outbox_id, data.error)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await session.commit()
    return row


@router.post("/targets", response_model=TargetOut, status_code=status.HTTP_201_CREATED)
async def create_target(data: TargetCreate, session: SessionDep) -> models.Target:
    """Зарегистрировать цель публикации (нужна, чтобы publish знал chat_id)."""
    existing = await session.scalar(
        select(models.Target).where(models.Target.chat_id == data.chat_id)
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="target с таким chat_id уже есть")
    target = models.Target(
        chat_id=data.chat_id,
        type=data.type,
        title=data.title,
        topic_id=data.topic_id,
        linked_chat_id=data.linked_chat_id,
    )
    session.add(target)
    await session.commit()
    return target


@router.get("/targets", response_model=list[TargetOut])
async def list_targets(session: SessionDep) -> list[models.Target]:
    """Список целей публикации."""
    stmt = select(models.Target).order_by(models.Target.id)
    return list((await session.execute(stmt)).scalars().all())
