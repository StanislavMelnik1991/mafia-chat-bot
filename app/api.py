"""Внутренний HTTP API среза A.

Авторизация — общий заголовок ``X-Admin-Token`` (см. app/security.py).
Все роуты ниже доступны только с ним.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, services
from app.db import get_session
from app.schemas import (
    EventCreate,
    EventDetail,
    EventOut,
    GameCreate,
    GameOut,
    GameResultIn,
    GamesOut,
    OutboxDoneIn,
    OutboxFailIn,
    OutboxOut,
    ParticipantsOut,
    PlayerBrief,
    PlayerStatsOut,
    PublicationOut,
    PublishIn,
    PublishOut,
    RegistrationIn,
    RegistrationOut,
    RegistrationPatchIn,
    RoleCreate,
    RoleOut,
    ScheduleEventOut,
    ScheduleOut,
    SchedulePublicationOut,
    TargetCreate,
    TargetOut,
    TargetPatch,
)
from app.security import require_admin

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


def _as_http(exc: services.DomainError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _aware(value: datetime | None) -> datetime | None:
    """Naive-дату из query считаем UTC — так же трактуется ``starts_at`` события."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _schedule_event(
    event: models.Event,
    registered: bool,
    publications: list[tuple[models.Publication, str | None]],
) -> ScheduleEventOut:
    """Строка расписания: шапка поста, отметка записи и публикации со ссылками."""
    return ScheduleEventOut(
        id=event.id,
        title=event.title,
        kind=event.kind,
        format=event.format,
        starts_at=event.starts_at,
        ends_at=event.ends_at,
        venue=event.venue,
        host_name=event.host_name,
        status=event.status,
        registered=registered,
        publications=[
            SchedulePublicationOut(
                target_id=publication.target_id,
                kind=publication.kind,
                message_id=publication.message_id,
                thread_id=publication.thread_id,
                username=username,
            )
            for publication, username in publications
        ],
    )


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
        player=(
            PlayerBrief(**brief) if (brief := services.player_brief(reg, player)) else None
        ),
    )


@router.post("/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(data: EventCreate, session: SessionDep) -> models.Event:
    """Создать событие. Валидация: starts_at в будущем, capacity > 0."""
    event = await services.create_event(session, data)
    await session.commit()
    return event


@router.get("/events", response_model=ScheduleOut)
async def list_events(
    session: SessionDep,
    date_from: Annotated[datetime | None, Query(alias="from")] = None,
    date_to: Annotated[datetime | None, Query(alias="to")] = None,
    tg_id: Annotated[int | None, Query()] = None,
    event_status: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = services.SCHEDULE_DEFAULT_LIMIT,
) -> ScheduleOut:
    """Расписание: события окна по возрастанию начала, отметка записи и ссылки.

    По умолчанию окно — неделя от текущего момента: ``from=now``,
    ``to=from+7 дней``. ``tg_id`` включает отметку ``registered`` (у события есть
    регистрация этого игрока со статусом ``registered``), ``status`` фильтрует
    по статусу события (например, ``published``). ``limit`` — 20 по умолчанию.
    """
    start = _aware(date_from) or datetime.now(UTC)
    end = _aware(date_to)
    if end is None:
        end = start + timedelta(days=services.SCHEDULE_DEFAULT_DAYS)
    if end < start:
        raise HTTPException(status_code=422, detail="to должен быть позже from")
    rows = await services.events_window(
        session,
        starts_from=start,
        starts_to=end,
        tg_id=tg_id,
        status=event_status,
        limit=limit,
    )
    return ScheduleOut(items=[_schedule_event(*row) for row in rows])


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
        username=data.username,
        topic_id=data.topic_id,
        linked_chat_id=data.linked_chat_id,
    )
    session.add(target)
    await session.commit()
    return target


@router.patch("/targets/{target_id}", response_model=TargetOut)
async def update_target(
    target_id: int, data: TargetPatch, session: SessionDep
) -> models.Target:
    """Уточнить цель: username канала (для ссылок в расписании), название, активность.

    Явно переданный ``username: null`` очищает поле; отсутствие ключа его не трогает.
    """
    try:
        target = await services.get_target(session, target_id)
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    if data.title is not None:
        target.title = data.title.strip()
    if data.is_active is not None:
        target.is_active = data.is_active
    if "username" in data.model_fields_set:
        target.username = data.username
    await session.commit()
    return target


@router.get("/targets", response_model=list[TargetOut])
async def list_targets(session: SessionDep) -> list[models.Target]:
    """Список целей публикации."""
    stmt = select(models.Target).order_by(models.Target.id)
    return list((await session.execute(stmt)).scalars().all())


# --------------------------------------------------------------------------- #
# Учёт партий: роли, партии, результаты
# --------------------------------------------------------------------------- #


@router.post("/roles", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
async def create_role(data: RoleCreate, session: SessionDep) -> models.Role:
    """Завести роль клуба: slug можно не передавать — он выводится из title."""
    try:
        role = await services.create_role(session, title=data.title, slug=data.slug)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await session.commit()
    return role


@router.get("/roles", response_model=list[RoleOut])
async def list_roles(session: SessionDep) -> list[models.Role]:
    """Роли клуба: сид миграции и добавленные админом."""
    return await services.list_roles(session)


@router.post(
    "/events/{event_id}/games",
    response_model=GameOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_game(
    event_id: int, data: GameCreate, session: SessionDep
) -> dict[str, Any]:
    """Создать партию события; без ``seq`` — следующий номер по порядку."""
    try:
        event = await services.get_event(session, event_id)
        game = await services.create_game(
            session, event, seq=data.seq, seats_count=data.seats_count
        )
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    payload = await services.game_view(session, game)
    await session.commit()
    return payload


@router.get("/events/{event_id}/games", response_model=GamesOut)
async def list_games(event_id: int, session: SessionDep) -> GamesOut:
    """Партии события с участниками; ``scored`` — есть ли выставленные баллы."""
    try:
        await services.get_event(session, event_id)
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    items = await services.event_games(session, event_id)
    return GamesOut(event_id=event_id, items=[GameOut(**item) for item in items])


@router.put("/games/{game_id}/results", response_model=GameOut)
async def replace_results(
    game_id: int, data: list[GameResultIn], session: SessionDep
) -> dict[str, Any]:
    """Идемпотентно заменить результаты партии одним набором."""
    try:
        game = await services.get_game(session, game_id)
        payload = await services.replace_results(session, game, data)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await session.commit()
    return payload


# --------------------------------------------------------------------------- #
# Статистика игрока
# --------------------------------------------------------------------------- #


@router.get("/players/{tg_id}/stats", response_model=PlayerStatsOut)
async def player_stats(
    tg_id: int,
    session: SessionDep,
    date_from: Annotated[datetime | None, Query(alias="from")] = None,
    date_to: Annotated[datetime | None, Query(alias="to")] = None,
) -> PlayerStatsOut:
    """Статистика игрока за период: игры, победы, роли и баллы.

    Без ``from`` — всё время, без ``to`` — до текущего момента. Период считается
    по дате записи партии. Неизвестный ``tg_id`` — 404: бот по нему говорит,
    что профиля нет. Считаются только собственные регистрации игрока — гости и
    анонимы в статистику не попадают.
    """
    start = _aware(date_from)
    end = _aware(date_to) or datetime.now(UTC)
    if start is not None and end < start:
        raise HTTPException(status_code=422, detail="to должен быть позже from")
    try:
        payload = await services.player_stats(
            session, tg_id, date_from=start, date_to=end
        )
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    return PlayerStatsOut(**payload)
