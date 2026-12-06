"""Внутренний HTTP API среза A.

Авторизация — общий заголовок ``X-Admin-Token`` (см. app/security.py).
Все роуты ниже доступны только с ним.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, services
from app.db import get_session
from app.schemas import (
    ApiTokenCreated,
    ApiTokenIn,
    ApiTokenOut,
    ContentPostIn,
    ContentPostOut,
    ContentPostPatchIn,
    ContentPostsOut,
    EventCreate,
    EventDetail,
    EventOut,
    GameCreate,
    GameOut,
    GameResultIn,
    GamesOut,
    MediaOut,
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
    StaffIn,
    StaffOut,
    StaffPatch,
    TargetCreate,
    TargetOut,
    TargetPatch,
)
from app.security import (
    ROLE_OWNER,
    ROLE_SERVICE,
    ROLE_STAFF,
    Actor,
    audit,
    current_actor,
    require,
)
from app.tokens import ensure_staff, issue_token, revoke_token

SessionDep = Annotated[AsyncSession, Depends(get_session)]

StaffDep = Annotated[Actor, Depends(require(ROLE_STAFF))]
OwnerDep = Annotated[Actor, Depends(require(ROLE_OWNER))]
ServiceDep = Annotated[Actor, Depends(require(ROLE_SERVICE))]

router = APIRouter(prefix="/api", dependencies=[Depends(current_actor)])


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


# --------------------------------------------------------------------------- #
# Медиа: загрузка и отдача обложек
# --------------------------------------------------------------------------- #


@router.post("/media", response_model=MediaOut, status_code=status.HTTP_201_CREATED)
async def upload_media(
    session: SessionDep,
    actor: StaffDep,
    file: Annotated[UploadFile, File()],
) -> MediaOut:
    """Загрузить обложку: JPEG/PNG/WebP, размер до MEDIA_MAX_BYTES.

    Формат определяется по магическим байтам, а не по имени файла или
    Content-Type: иначе 415; пустой файл или больше лимита — 413. Ответ —
    ``MediaOut`` с ``url``. Повторная загрузка тех же байтов возвращает
    существующую строку (дедуп по sha256), второго файла на диске не появляется.
    """
    data = await file.read()
    try:
        media, _created = await services.store_media(session, data)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="upload",
        object_type="media",
        object_id=media.id,
        payload={
            "sha256": media.sha256,
            "content_type": media.content_type,
            "size_bytes": media.size_bytes,
            "path": media.path,
        },
    )
    await session.commit()
    return MediaOut.model_validate(media)


@router.get("/media/{media_id}", response_class=FileResponse)
async def get_media(
    media_id: int, session: SessionDep, _actor: StaffDep
) -> FileResponse:
    """Отдать байты обложки: content_type из строки и immutable-кеш на год.

    404 — если строки нет или файл по её пути удалён руками.
    """
    try:
        media = await services.get_media(session, media_id)
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    path = services.media_file_path(media)
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"файл медиа {media_id} не найден")
    return FileResponse(
        path,
        media_type=media.content_type,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@router.post("/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(
    data: EventCreate, session: SessionDep, actor: StaffDep
) -> models.Event:
    """Создать событие. Валидация: starts_at в будущем, capacity > 0.

    ``cover_media_id`` — id уже загруженного файла (``POST /api/media``);
    несуществующий id — 422 с текстом, а не 500 от внешнего ключа.
    """
    try:
        event = await services.create_event(session, data)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="create",
        object_type="event",
        object_id=event.id,
        payload={
            "title": event.title,
            "kind": event.kind,
            "starts_at": event.starts_at.isoformat(),
            "cover_media_id": event.cover_media_id,
        },
    )
    await session.commit()
    return event


@router.get("/events", response_model=ScheduleOut)
async def list_events(
    session: SessionDep,
    _actor: StaffDep,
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
async def get_event(event_id: int, session: SessionDep, _actor: StaffDep) -> EventDetail:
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


@router.post("/events/{event_id}/cover", response_model=EventOut)
async def upload_event_cover(
    event_id: int,
    session: SessionDep,
    actor: StaffDep,
    file: Annotated[UploadFile, File()],
) -> models.Event:
    """Загрузить файл и поставить обложку события одной операцией.

    Только для черновика: у события в любом другом статусе — 409 «обложку
    опубликованного события не меняем». Файл сохраняется по тем же правилам,
    что и ``POST /api/media`` (415/413, дедуп по sha256).
    """
    try:
        event = await services.get_event(session, event_id)
        services.check_cover_editable(event)
        media, _created = await services.store_media(session, await file.read())
        await services.set_event_cover(session, event, media)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="upload_cover",
        object_type="event",
        object_id=event.id,
        payload={
            "media_id": media.id,
            "sha256": media.sha256,
            "content_type": media.content_type,
        },
    )
    await session.commit()
    return event


@router.delete("/events/{event_id}/cover", response_model=EventOut)
async def delete_event_cover(
    event_id: int, session: SessionDep, actor: StaffDep
) -> models.Event:
    """Снять обложку (``cover_media_id = NULL``): только у черновика, иначе 409.

    Идемпотентно: у события без обложки возвращает то же состояние.
    """
    try:
        event = await services.get_event(session, event_id)
        services.check_cover_editable(event)
        previous = event.cover_media_id
        await services.clear_event_cover(session, event)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="delete_cover",
        object_type="event",
        object_id=event.id,
        payload={"media_id": previous},
    )
    await session.commit()
    return event


@router.post(
    "/events/{event_id}/publish",
    response_model=PublishOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def publish_event(
    event_id: int, data: PublishIn, session: SessionDep, actor: StaffDep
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
    await audit(
        session,
        actor,
        action="publish",
        object_type="event",
        object_id=event.id,
        payload={"target_id": data.target_id, "kind": "players"},
    )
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
    actor: StaffDep,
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
    await audit(
        session,
        actor,
        action="register",
        object_type="registration",
        object_id=reg.id,
        payload={
            "event_id": reg.event_id,
            "kind": payload.kind,
            "created": created,
            "status": reg.status,
        },
    )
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
    actor: StaffDep,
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
    await audit(
        session,
        actor,
        action="update",
        object_type="registration",
        object_id=reg.id,
        payload={
            "event_id": reg.event_id,
            "table_no": reg.table_no,
            "arrival_time": reg.arrival_time,
        },
    )
    await session.commit()
    return payload


@router.delete(
    "/events/{event_id}/registrations/{registration_id}",
    response_model=RegistrationOut,
)
async def cancel_registration(
    event_id: int, registration_id: int, session: SessionDep, actor: StaffDep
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
    await audit(
        session,
        actor,
        action="cancel",
        object_type="registration",
        object_id=reg.id,
        payload={"event_id": reg.event_id, "status": reg.status},
    )
    await session.commit()
    return payload


@router.get("/events/{event_id}/participants", response_model=ParticipantsOut)
async def list_participants(
    event_id: int, session: SessionDep, _actor: StaffDep
) -> ParticipantsOut:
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
    _actor: ServiceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[models.Outbox]:
    """Строки к отправке: status=pending и available_at <= now()."""
    return await services.pending_outbox(session, limit)


@router.post("/outbox/{outbox_id}/done", response_model=OutboxOut)
async def outbox_done(
    outbox_id: int, data: OutboxDoneIn, session: SessionDep, actor: ServiceDep
) -> models.Outbox:
    """Отметить строку отправленной (message_id и photo_message_id — необязательные)."""
    try:
        row = await services.mark_sent(
            session, outbox_id, data.message_id, data.photo_message_id
        )
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="sent",
        object_type="outbox",
        object_id=row.id,
        payload={"event_id": row.event_id, "kind": row.kind},
    )
    await session.commit()
    return row


@router.post("/outbox/{outbox_id}/fail", response_model=OutboxOut)
async def outbox_fail(
    outbox_id: int, data: OutboxFailIn, session: SessionDep, actor: ServiceDep
) -> models.Outbox:
    """Отметить строку неуспешной и сохранить текст ошибки."""
    try:
        row = await services.mark_failed(session, outbox_id, data.error)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="failed",
        object_type="outbox",
        object_id=row.id,
        payload={"event_id": row.event_id, "kind": row.kind, "error": data.error[:200]},
    )
    await session.commit()
    return row


@router.post("/targets", response_model=TargetOut, status_code=status.HTTP_201_CREATED)
async def create_target(
    data: TargetCreate, session: SessionDep, actor: OwnerDep
) -> models.Target:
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
    await session.flush()
    await audit(
        session,
        actor,
        action="create",
        object_type="target",
        object_id=target.id,
        payload={"chat_id": target.chat_id, "type": target.type, "title": target.title},
    )
    await session.commit()
    return target


@router.patch("/targets/{target_id}", response_model=TargetOut)
async def update_target(
    target_id: int, data: TargetPatch, session: SessionDep, actor: OwnerDep
) -> models.Target:
    """Уточнить цель: username канала (для ссылок в расписании), название, активность.

    Явно переданный ``username: null`` очищает поле; отсутствие ключа его не трогает.
    """
    try:
        target = await services.get_target(session, target_id)
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    changed: dict[str, Any] = {}
    if data.title is not None:
        target.title = data.title.strip()
        changed["title"] = target.title
    if data.is_active is not None:
        target.is_active = data.is_active
        changed["is_active"] = target.is_active
    if "username" in data.model_fields_set:
        target.username = data.username
        changed["username"] = target.username
    await session.flush()
    await audit(
        session,
        actor,
        action="update",
        object_type="target",
        object_id=target.id,
        payload={"changed": changed},
    )
    await session.commit()
    return target


@router.get("/targets", response_model=list[TargetOut])
async def list_targets(session: SessionDep, _actor: OwnerDep) -> list[models.Target]:
    """Список целей публикации."""
    stmt = select(models.Target).order_by(models.Target.id)
    return list((await session.execute(stmt)).scalars().all())


# --------------------------------------------------------------------------- #
# Учёт партий: роли, партии, результаты
# --------------------------------------------------------------------------- #


@router.post("/roles", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
async def create_role(
    data: RoleCreate, session: SessionDep, actor: StaffDep
) -> models.Role:
    """Завести роль клуба: slug можно не передавать — он выводится из title."""
    try:
        role = await services.create_role(session, title=data.title, slug=data.slug)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="create",
        object_type="role",
        object_id=role.id,
        payload={"slug": role.slug, "title": role.title},
    )
    await session.commit()
    return role


@router.get("/roles", response_model=list[RoleOut])
async def list_roles(session: SessionDep, _actor: StaffDep) -> list[models.Role]:
    """Роли клуба: сид миграции и добавленные админом."""
    return await services.list_roles(session)


@router.post(
    "/events/{event_id}/games",
    response_model=GameOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_game(
    event_id: int, data: GameCreate, session: SessionDep, actor: StaffDep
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
    await audit(
        session,
        actor,
        action="create",
        object_type="game",
        object_id=game.id,
        payload={"event_id": event.id, "seq": game.seq},
    )
    await session.commit()
    return payload


@router.get("/events/{event_id}/games", response_model=GamesOut)
async def list_games(
    event_id: int, session: SessionDep, _actor: StaffDep
) -> GamesOut:
    """Партии события с участниками; ``scored`` — есть ли выставленные баллы."""
    try:
        await services.get_event(session, event_id)
    except services.DomainError as exc:
        raise _as_http(exc) from exc
    items = await services.event_games(session, event_id)
    return GamesOut(event_id=event_id, items=[GameOut(**item) for item in items])


@router.put("/games/{game_id}/results", response_model=GameOut)
async def replace_results(
    game_id: int, data: list[GameResultIn], session: SessionDep, actor: StaffDep
) -> dict[str, Any]:
    """Идемпотентно заменить результаты партии одним набором."""
    try:
        game = await services.get_game(session, game_id)
        payload = await services.replace_results(session, game, data)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    await audit(
        session,
        actor,
        action="replace",
        object_type="game_results",
        object_id=game.id,
        payload={"event_id": game.event_id, "participants": len(data)},
    )
    await session.commit()
    return payload


# --------------------------------------------------------------------------- #
# Статистика игрока
# --------------------------------------------------------------------------- #


@router.get("/players/{tg_id}/stats", response_model=PlayerStatsOut)
async def player_stats(
    tg_id: int,
    session: SessionDep,
    _actor: StaffDep,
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


# --------------------------------------------------------------------------- #
# Контент-посты: публикация, правка и снятие свободного текста
# --------------------------------------------------------------------------- #


def _audit_actor(actor: Actor, fallback_tg: int | None) -> Actor:
    """Авторство для audit_log: заголовок/владелец токена, иначе автор поста.

    Без фолбэка запись аудита сервисного вызова осталась бы без actor_tg_id —
    а по контракту у мутаций он должен быть.
    """
    if actor.tg_id is not None or fallback_tg is None:
        return actor
    return replace(actor, tg_id=fallback_tg)


@router.post("/posts", response_model=ContentPostOut, status_code=status.HTTP_201_CREATED)
async def create_post(
    data: ContentPostIn, session: SessionDep, actor: StaffDep
) -> dict[str, Any]:
    """Опубликовать пост свободным текстом: без рендера, текст как есть.

    Пост уходит в Telegram через outbox (kind=content). Два одинаковых текста —
    два разных поста: дедупликации по содержимому нет. Автор — ``author_tg_id``
    из тела, а без него — актор запроса (``X-Actor-Tg-Id``/владелец токена).
    """
    author_tg = data.author_tg_id if data.author_tg_id is not None else actor.tg_id
    if author_tg is None:
        raise HTTPException(
            status_code=422,
            detail="нужен author_tg_id в теле или заголовок X-Actor-Tg-Id",
        )
    try:
        post, row = await services.create_content_post(
            session, data, author_tg_id=author_tg
        )
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    payload = await services.content_post_view(session, post.id)
    await audit(
        session,
        _audit_actor(actor, author_tg),
        action="create",
        object_type="content_post",
        object_id=post.id,
        payload={
            "target_id": post.target_id,
            "event_id": post.event_id,
            "author_tg_id": post.author_tg_id,
            "publication_id": post.publication_id,
            "outbox_id": row.id,
            "chars": len(post.text),
        },
    )
    await session.commit()
    return payload


@router.put("/posts/{post_id}", response_model=ContentPostOut)
async def update_post(
    post_id: int, data: ContentPostPatchIn, session: SessionDep, actor: StaffDep
) -> dict[str, Any]:
    """Заменить текст поста: правка сообщения через outbox-edit с дебаунсом."""
    try:
        post, row = await services.update_content_post(session, post_id, data.text)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    payload = await services.content_post_view(session, post.id)
    if row is not None:
        await audit(
            session,
            _audit_actor(actor, post.author_tg_id),
            action="update",
            object_type="content_post",
            object_id=post.id,
            payload={
                "author_tg_id": post.author_tg_id,
                "outbox_id": row.id,
                "chars": len(post.text),
            },
        )
    await session.commit()
    return payload


@router.delete("/posts/{post_id}", response_model=ContentPostOut)
async def delete_post(
    post_id: int, session: SessionDep, actor: StaffDep
) -> dict[str, Any]:
    """Снять пост: статус deleted и удаление сообщения в канале.

    Идемпотентно: повторный DELETE возвращает 200 и то же состояние, второй
    строки outbox и второго аудита не появляется.
    """
    try:
        post, row = await services.delete_content_post(session, post_id)
    except services.DomainError as exc:
        await session.rollback()
        raise _as_http(exc) from exc
    payload = await services.content_post_view(session, post.id)
    if row is not None:
        await audit(
            session,
            _audit_actor(actor, post.author_tg_id),
            action="delete",
            object_type="content_post",
            object_id=post.id,
            payload={
                "author_tg_id": post.author_tg_id,
                "outbox_id": row.id,
                "message_id": payload["message_id"],
            },
        )
    await session.commit()
    return payload


@router.get("/posts", response_model=ContentPostsOut)
async def list_posts(
    session: SessionDep,
    _actor: StaffDep,
    date_from: Annotated[datetime | None, Query(alias="from")] = None,
    date_to: Annotated[datetime | None, Query(alias="to")] = None,
    author_tg_id: Annotated[int | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ContentPostsOut:
    """Посты окна создания по возрастанию времени: автор и ссылка на сообщение."""
    start = _aware(date_from)
    end = _aware(date_to)
    if start is not None and end is not None and end < start:
        raise HTTPException(status_code=422, detail="to должен быть позже from")
    items = await services.content_posts_list(
        session,
        date_from=start,
        date_to=end,
        author_tg_id=author_tg_id,
        limit=limit,
    )
    return ContentPostsOut(items=[ContentPostOut(**item) for item in items])


# --------------------------------------------------------------------------- #
# Сотрудники и токены: управление только owner
# --------------------------------------------------------------------------- #


@router.get("/staff", response_model=list[StaffOut])
async def list_staff(session: SessionDep, _actor: OwnerDep) -> list[models.Staff]:
    """Сотрудники клуба: tg_id, имя, роль и активность."""
    stmt = select(models.Staff).order_by(models.Staff.created_at, models.Staff.tg_id)
    return list((await session.execute(stmt)).scalars().all())


@router.post("/staff", response_model=StaffOut)
async def save_staff(
    data: StaffIn, session: SessionDep, actor: OwnerDep, response: Response
) -> models.Staff:
    """Создать или обновить сотрудника по tg_id: 201 при создании, 200 при правке."""
    existing = await session.get(models.Staff, data.tg_id)
    staff = await ensure_staff(
        session, tg_id=data.tg_id, name=data.name, role=data.role
    )
    staff.active = data.active
    await session.flush()
    await audit(
        session,
        actor,
        action="create" if existing is None else "update",
        object_type="staff",
        object_id=staff.tg_id,
        payload={"name": staff.name, "role": staff.role, "active": staff.active},
    )
    await session.commit()
    response.status_code = (
        status.HTTP_201_CREATED if existing is None else status.HTTP_200_OK
    )
    return staff


@router.patch("/staff/{tg_id}", response_model=StaffOut)
async def patch_staff(
    tg_id: int, data: StaffPatch, session: SessionDep, actor: OwnerDep
) -> models.Staff:
    """Точечно изменить имя, роль или активность сотрудника."""
    staff = await session.get(models.Staff, tg_id)
    if staff is None:
        raise HTTPException(status_code=404, detail=f"сотрудник {tg_id} не найден")
    changed: dict[str, Any] = {}
    if data.name is not None:
        staff.name = data.name
        changed["name"] = staff.name
    if data.role is not None:
        staff.role = data.role
        changed["role"] = staff.role
    if data.active is not None:
        staff.active = data.active
        changed["active"] = staff.active
    await session.flush()
    await audit(
        session,
        actor,
        action="update",
        object_type="staff",
        object_id=staff.tg_id,
        payload={"changed": changed},
    )
    await session.commit()
    return staff


@router.get("/tokens", response_model=list[ApiTokenOut])
async def list_tokens(session: SessionDep, _actor: OwnerDep) -> list[models.ApiToken]:
    """Токены без секрета: только id, роль, подпись, привязка и отзыв."""
    stmt = select(models.ApiToken).order_by(models.ApiToken.id)
    return list((await session.execute(stmt)).scalars().all())


@router.post("/tokens", response_model=ApiTokenCreated, status_code=status.HTTP_201_CREATED)
async def create_token(
    data: ApiTokenIn, session: SessionDep, actor: OwnerDep
) -> ApiTokenCreated:
    """Выпустить токен сотруднику: открытое значение видно только в этом ответе."""
    if data.staff_id is not None:
        staff = await session.get(models.Staff, data.staff_id)
        if staff is None:
            raise HTTPException(
                status_code=404, detail=f"сотрудник {data.staff_id} не найден"
            )
        if staff.role != data.role:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"роль токена «{data.role}» не совпадает с ролью "
                    f"сотрудника «{staff.role}»"
                ),
            )
    row, raw = await issue_token(
        session, role=data.role, label=data.label, staff_id=data.staff_id
    )
    await audit(
        session,
        actor,
        action="create",
        object_type="api_token",
        object_id=row.id,
        payload={"role": row.role, "label": row.label, "staff_id": row.staff_id},
    )
    await session.commit()
    return ApiTokenCreated(**ApiTokenOut.model_validate(row).model_dump(), token=raw)


@router.delete("/tokens/{token_id}", response_model=ApiTokenOut)
async def delete_token(
    token_id: int, session: SessionDep, actor: OwnerDep
) -> models.ApiToken:
    """Отозвать токен: revoked_at ставится, строка остаётся в истории."""
    row = await revoke_token(session, token_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"токен {token_id} не найден")
    await audit(
        session,
        actor,
        action="revoke",
        object_type="api_token",
        object_id=row.id,
        payload={"role": row.role, "label": row.label, "staff_id": row.staff_id},
    )
    await session.commit()
    return row
