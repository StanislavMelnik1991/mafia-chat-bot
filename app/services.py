"""Сервисы домена: события, публикации, регистрации, очередь отправки.

Все изменения состояния проходят через эти функции; роутеры в ``app/api.py``
только валидируют вход и коммитят транзакцию.
"""

from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.config import settings
from app.nicks import clean_nick, nick_slug
from app.render import Participant, players_text, render_hash
from app.schemas import ContentPostIn, EventCreate, GameResultIn, RegistrationIn

# Окно склейки поста «участники». Поллер бота просыпается раз в 1 с, поэтому
# задержка «регистрация → правка поста» укладывается в 3 с (было 3 с + 2 с = до 5 с).
PLAYERS_DEBOUNCE_SECONDS = 1.5

# Гость без имени в посте выглядит как «+1», а не «Гость <хозяин>».
GUEST_LABEL = "+1"


class DomainError(Exception):
    """Доменная ошибка с HTTP-кодом для роутера."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


# --------------------------------------------------------------------------- #
# Игроки и представление участников
# --------------------------------------------------------------------------- #


def display_name(reg: models.Registration, player: models.Player | None) -> str:
    """Имя для поста и API: снимок регистрации, иначе ник, иначе техническая подпись."""
    if reg.is_anonymous:
        return reg.display_snapshot or f"Аноним {reg.anon_seq}"
    if player is not None and player.kind == "guest" and not (
        reg.display_snapshot or player.nick_display
    ):
        return GUEST_LABEL
    if reg.display_snapshot:
        return reg.display_snapshot
    if player is not None and player.nick_display:
        return player.nick_display
    if player is not None:
        return f"Игрок {player.id}"
    return "Без имени"


def registration_kind(reg: models.Registration, player: models.Player | None) -> str:
    """registered / guest / anonymous — в терминах API."""
    if reg.is_anonymous:
        return "anonymous"
    if player is not None and player.kind == "guest":
        return "guest"
    return "registered"


def player_has_nick(player: models.Player | None) -> bool:
    """Ник у игрока уже есть (nick_display и slug заполнены) — спрашивать нечего.

    Только каноничный ник считается известным: строка, где остался один
    ``nick_display`` без slug, ещё не прошла канонизацию.
    """
    if player is None:
        return False
    return bool(player.nick_display and player.nick_slug)


def player_brief(
    reg: models.Registration, player: models.Player | None
) -> dict[str, Any] | None:
    """Объект ``player`` ответа регистрации: id, tg_id, ник и признак has_nick."""
    if player is None:
        return None
    return {
        "id": player.id,
        "tg_id": player.tg_id,
        "nick": player.nick_display,
        "display": display_name(reg, player),
        "has_nick": player_has_nick(player),
    }


def participant(reg: models.Registration, player: models.Player | None) -> Participant:
    kind = registration_kind(reg, player)
    if kind == "guest":
        # Гостю в посте нужен только явный человекопонятный ник: «+1 (Имя)».
        name = reg.display_snapshot or (player.nick_display if player is not None else None)
        display = name or ""
    else:
        display = display_name(reg, player)
    return Participant(
        display_name=display,
        kind=kind,
        arrival_time=reg.arrival_time,
        table_no=reg.table_no or 1,
    )


async def participants_rows(
    session: AsyncSession, event_id: int
) -> list[tuple[models.Registration, models.Player | None]]:
    """Активные регистрации в порядке заявок: стол, затем время создания."""
    stmt = (
        select(models.Registration, models.Player)
        .outerjoin(models.Player, models.Registration.player_id == models.Player.id)
        .where(
            models.Registration.event_id == event_id,
            models.Registration.status == "registered",
        )
        .order_by(
            models.Registration.table_no,
            models.Registration.created_at,
            models.Registration.id,
        )
    )
    rows = (await session.execute(stmt)).all()
    return [(reg, player) for reg, player in rows]


async def participants_view(session: AsyncSession, event_id: int) -> list[dict[str, Any]]:
    """Список участников для API в порядке постов."""
    rows = await participants_rows(session, event_id)
    result: list[dict[str, Any]] = []
    for reg, player in rows:
        result.append(
            {
                "id": reg.id,
                "event_id": reg.event_id,
                "player_id": reg.player_id,
                "kind": registration_kind(reg, player),
                "is_anonymous": reg.is_anonymous,
                "display": display_name(reg, player),
                "anon_seq": reg.anon_seq,
                "status": reg.status,
                "source": reg.source,
                "seat_no": reg.seat_no,
                "table_no": reg.table_no or 1,
                "arrival_time": reg.arrival_time,
                "created_at": reg.created_at,
                "player": player_brief(reg, player),
            }
        )
    return result


# --------------------------------------------------------------------------- #
# Медиа-хранилище обложек
# --------------------------------------------------------------------------- #

# Формат определяется по магическим байтам, а не по имени файла и не по
# Content-Type запроса: клиент может прислать что угодно с любым расширением.
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_RIFF_MAGIC = b"RIFF"
_WEBP_MAGIC = b"WEBP"

# Расширение файла по типу: путь на диске — MEDIA_ROOT/YYYY/MM/<sha256>.<ext>.
_MEDIA_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def sniff_media(data: bytes) -> str | None:
    """Content-Type по магическим байтам: JPEG, PNG или WebP; иначе None."""
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    if len(data) >= 12 and data.startswith(_RIFF_MAGIC) and data[8:12] == _WEBP_MAGIC:
        return "image/webp"
    return None


def media_file_path(media: models.Media) -> Path:
    """Абсолютный путь файла: корень из MEDIA_ROOT + относительный media.path."""
    return Path(settings.media_root) / media.path


def media_view(media: models.Media | None) -> dict[str, Any] | None:
    """Обложка в виде MediaOut (или None): так её отдают события и посты."""
    if media is None:
        return None
    return {
        "id": media.id,
        "sha256": media.sha256,
        "content_type": media.content_type,
        "size_bytes": media.size_bytes,
        "url": media.url,
    }


def photo_payload(media: models.Media | None) -> dict[str, Any] | None:
    """Блок ``photo`` для outbox: id файла и путь от MEDIA_ROOT, который знает бот."""
    if media is None:
        return None
    return {"media_id": media.id, "path": media.path}


def _write_media_file(media: models.Media, data: bytes) -> None:
    """Положить байты по ``media.path``: атомарно и без второго файла при дедупе.

    Если файл уже на месте (и того же размера), ничего не делаем; если его
    удалили руками — восстанавливаем: строка в БД без файла бесполезна.
    """
    target = media_file_path(media)
    if target.is_file() and target.stat().st_size == media.size_bytes:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


async def get_media(session: AsyncSession, media_id: int) -> models.Media:
    media = await session.get(models.Media, media_id)
    if media is None:
        raise DomainError(404, f"медиа {media_id} не найдено")
    return media


async def store_media(session: AsyncSession, data: bytes) -> tuple[models.Media, bool]:
    """Сохранить обложку: строка media и признак «создана этим вызовом».

    415 — не JPEG/PNG/WebP по магическим байтам, 413 — пустой файл или больше
    MEDIA_MAX_BYTES. Дедуп по sha256: повтор возвращает существующую строку,
    второго файла на диске не появляется.
    """
    if not data:
        raise DomainError(413, "файл пустой: нужен JPEG, PNG или WebP")
    limit = settings.media_max_bytes
    if len(data) > limit:
        raise DomainError(413, f"файл больше {limit} байт (получено {len(data)})")
    content_type = sniff_media(data)
    if content_type is None:
        raise DomainError(415, "поддерживаются только JPEG, PNG и WebP")
    sha256 = hashlib.sha256(data).hexdigest()

    existing = await session.scalar(
        select(models.Media).where(models.Media.sha256 == sha256)
    )
    if existing is not None:
        _write_media_file(existing, data)
        return existing, False

    now = datetime.now(UTC)
    path = f"{now:%Y/%m}/{sha256}{_MEDIA_EXTENSIONS[content_type]}"
    stmt = (
        pg_insert(models.Media)
        .values(
            sha256=sha256,
            path=path,
            content_type=content_type,
            size_bytes=len(data),
        )
        .on_conflict_do_nothing(constraint="uq_media_sha256")
        .returning(models.Media)
    )
    media = (await session.execute(stmt)).scalar_one_or_none()
    if media is None:
        # Параллельная загрузка тех же байтов успела первой — берём её строку.
        media = await session.scalar(
            select(models.Media).where(models.Media.sha256 == sha256)
        )
        if media is None:  # pragma: no cover — гонка с удалением строки
            raise DomainError(409, "не удалось сохранить файл: повторите загрузку")
        _write_media_file(media, data)
        return media, False
    _write_media_file(media, data)
    return media, True


async def attach_cover(session: AsyncSession, event: models.Event) -> None:
    """Подтянуть обложку в ``event.cover``: EventOut читает её без lazy-загрузки."""
    if event.cover_media_id is None:
        event.cover = None
        return
    event.cover = await session.get(models.Media, event.cover_media_id)


async def event_photo(session: AsyncSession, event: models.Event) -> dict[str, Any] | None:
    """Блок ``photo`` для outbox события: None, если обложки нет."""
    if event.cover_media_id is None:
        return None
    return photo_payload(await session.get(models.Media, event.cover_media_id))


def check_cover_editable(event: models.Event) -> None:
    if event.status != "draft":
        raise DomainError(409, "обложку опубликованного события не меняем")


async def set_event_cover(
    session: AsyncSession, event: models.Event, media: models.Media
) -> None:
    """Поставить обложку черновику; у не-draft — 409."""
    check_cover_editable(event)
    event.cover_media_id = media.id
    event.cover = media
    event.updated_at = datetime.now(UTC)
    await session.flush()


async def clear_event_cover(session: AsyncSession, event: models.Event) -> None:
    """Снять обложку черновику; у не-draft — 409."""
    check_cover_editable(event)
    event.cover_media_id = None
    event.cover = None
    event.updated_at = datetime.now(UTC)
    await session.flush()


# --------------------------------------------------------------------------- #
# События и публикации
# --------------------------------------------------------------------------- #


async def get_event(session: AsyncSession, event_id: int) -> models.Event:
    event = await session.get(models.Event, event_id)
    if event is None:
        raise DomainError(404, f"событие {event_id} не найдено")
    await attach_cover(session, event)
    return event


async def create_event(session: AsyncSession, data: EventCreate) -> models.Event:
    cover: models.Media | None = None
    if data.cover_media_id is not None:
        cover = await session.get(models.Media, data.cover_media_id)
        if cover is None:
            raise DomainError(
                422,
                f"обложка {data.cover_media_id} не найдена: сначала загрузите "
                "файл в POST /api/media",
            )
    event = models.Event(
        title=data.title.strip(),
        kind=data.kind,
        format=data.format,
        starts_at=data.starts_at,
        ends_at=data.ends_at,
        venue=data.venue,
        host_name=data.host_name,
        capacity=data.capacity,
        tables_count=data.tables_count,
        table_capacities=data.table_capacities,
        cta_text=data.cta_text,
        notes=data.notes,
        cover_media_id=data.cover_media_id,
        cover=cover,
        status="draft",
    )
    session.add(event)
    await session.flush()
    return event


async def get_target(session: AsyncSession, target_id: int) -> models.Target:
    target = await session.get(models.Target, target_id)
    if target is None:
        raise DomainError(404, f"цель {target_id} не найдена")
    return target


async def publications_of(session: AsyncSession, event_id: int) -> list[models.Publication]:
    stmt = (
        select(models.Publication)
        .where(models.Publication.event_id == event_id)
        .order_by(models.Publication.kind, models.Publication.target_id)
    )
    return list((await session.execute(stmt)).scalars().all())


# --------------------------------------------------------------------------- #
# Расписание игрока: события окна, отметка записи, публикации со ссылками
# --------------------------------------------------------------------------- #

SCHEDULE_DEFAULT_DAYS = 7
SCHEDULE_DEFAULT_LIMIT = 20


async def events_window(
    session: AsyncSession,
    *,
    starts_from: datetime,
    starts_to: datetime,
    tg_id: int | None = None,
    status: str | None = None,
    limit: int = SCHEDULE_DEFAULT_LIMIT,
) -> list[tuple[models.Event, bool, list[tuple[models.Publication, str | None]]]]:
    """События окна ``[starts_from, starts_to]`` по возрастанию начала.

    Для каждого события отдаёт тройку: событие, отметку «игрок записан» (по
    регистрации со status='registered' для ``tg_id``) и публикации вместе с
    username цели — из них бот строит ссылку на пост.
    """
    stmt = select(models.Event).where(
        models.Event.starts_at >= starts_from,
        models.Event.starts_at <= starts_to,
    )
    if status is not None:
        stmt = stmt.where(models.Event.status == status)
    stmt = stmt.order_by(models.Event.starts_at, models.Event.id).limit(limit)
    events = list((await session.execute(stmt)).scalars().all())
    if not events:
        return []

    event_ids = [event.id for event in events]

    registered_ids: set[int] = set()
    if tg_id is not None:
        rows = await session.execute(
            select(models.Registration.event_id)
            .join(models.Player, models.Registration.player_id == models.Player.id)
            .where(
                models.Registration.event_id.in_(event_ids),
                models.Player.tg_id == tg_id,
                models.Registration.status == "registered",
            )
        )
        registered_ids = {int(event_id) for event_id in rows.scalars()}

    publications: dict[int, list[tuple[models.Publication, str | None]]] = defaultdict(list)
    pub_rows = await session.execute(
        select(models.Publication, models.Target.username)
        .outerjoin(models.Target, models.Publication.target_id == models.Target.id)
        .where(models.Publication.event_id.in_(event_ids))
        .order_by(
            models.Publication.event_id,
            models.Publication.kind,
            models.Publication.target_id,
        )
    )
    for publication, username in pub_rows:
        publications[publication.event_id].append((publication, username))

    return [
        (event, event.id in registered_ids, publications[event.id]) for event in events
    ]


async def render_players_post(session: AsyncSession, event: models.Event) -> str:
    """Текст единственного поста события: шапка + столы + призыв."""
    rows = await participants_rows(session, event.id)
    return players_text(event, [participant(reg, player) for reg, player in rows])


async def publish_event(
    session: AsyncSession, event: models.Event, target_id: int
) -> tuple[list[models.Publication], list[models.Outbox]]:
    """Ставит в очередь пост события; повторный вызов не плодит строк.

    Отдельного анонса больше нет: шапка живёт внутри того же поста, который
    правится по мере записи (kind=players).
    """
    target = await get_target(session, target_id)
    if not target.is_active:
        raise DomainError(409, f"цель {target_id} неактивна")

    kind = "players"
    body = await render_players_post(session, event)
    digest = render_hash(body)

    pub_stmt = (
        pg_insert(models.Publication)
        .values(
            event_id=event.id,
            target_id=target.id,
            kind=kind,
            thread_id=target.topic_id,
            rendered_hash=digest,
            updated_at=func.clock_timestamp(),
        )
        .on_conflict_do_update(
            constraint="uq_publications_event_target_kind",
            set_={
                "thread_id": target.topic_id,
                "rendered_hash": digest,
                "updated_at": func.clock_timestamp(),
            },
        )
        .returning(models.Publication)
    )
    publication = (await session.execute(pub_stmt)).scalars().one()

    payload: dict[str, Any] = {"text": body, "kind": kind, "target_id": target.id}
    # Обложка едет рядом с текстом: бот сам решает, подпись это или отдельное фото.
    photo = await event_photo(session, event)
    if photo is not None:
        payload["photo"] = photo
    out_stmt = (
        pg_insert(models.Outbox)
        .values(
            event_id=event.id,
            target_id=target.id,
            chat_id=target.chat_id,
            kind=kind,
            payload=payload,
            available_at=func.clock_timestamp(),
            status="pending",
            attempts=0,
        )
        .on_conflict_do_update(
            constraint="uq_outbox_event_target_kind",
            set_={
                "chat_id": target.chat_id,
                "payload": payload,
                "available_at": func.clock_timestamp(),
                "status": "pending",
                "attempts": 0,
                "last_error": None,
            },
        )
        .returning(models.Outbox)
    )
    outbox_row = (await session.execute(out_stmt)).scalars().one()

    event.status = "published"
    event.updated_at = func.clock_timestamp()
    await session.flush()
    return [publication], [outbox_row]


async def touch_players_post(session: AsyncSession, event_id: int) -> int:
    """Помечает пост события грязным: upsert outbox с дебаунсом 1.5 секунды.

    Возвращает число целей, которым назначена переотправка. Повторные вызовы
    обновляют ту же строку (event_id, target_id, 'players'), а не создают новую.
    """
    targets = (
        await session.execute(
            select(models.Publication.target_id, models.Publication.kind)
            .where(
                models.Publication.event_id == event_id,
                models.Publication.kind == "players",
            )
            .distinct()
        )
    ).all()
    if not targets:
        return 0

    event = await get_event(session, event_id)
    body = await render_players_post(session, event)
    digest = render_hash(body)
    photo = await event_photo(session, event)
    debounce = func.clock_timestamp() + func.make_interval(
        0, 0, 0, 0, 0, 0, PLAYERS_DEBOUNCE_SECONDS
    )

    touched = 0
    for (target_id, _kind) in targets:
        target = await get_target(session, target_id)
        payload: dict[str, Any] = {
            "text": body,
            "kind": "players",
            "target_id": target_id,
        }
        if photo is not None:
            payload["photo"] = photo
        stmt = (
            pg_insert(models.Outbox)
            .values(
                event_id=event_id,
                target_id=target_id,
                chat_id=target.chat_id,
                kind="players",
                payload=payload,
                available_at=debounce,
                status="pending",
                attempts=0,
            )
            .on_conflict_do_update(
                constraint="uq_outbox_event_target_kind",
                set_={
                    "chat_id": target.chat_id,
                    "payload": payload,
                    "available_at": debounce,
                    "status": "pending",
                    "attempts": 0,
                    "last_error": None,
                },
            )
        )
        await session.execute(stmt)
        await session.execute(
            update(models.Publication)
            .where(
                models.Publication.event_id == event_id,
                models.Publication.target_id == target_id,
                models.Publication.kind == "players",
            )
            .values(rendered_hash=digest, updated_at=func.clock_timestamp())
        )
        touched += 1
    return touched


# --------------------------------------------------------------------------- #
# Регистрации
# --------------------------------------------------------------------------- #


def _check_table(event: models.Event, table_no: int) -> int:
    tables = int(event.tables_count or 1)
    if not 1 <= table_no <= tables:
        raise DomainError(422, f"стол должен быть от 1 до {tables}")
    return table_no


async def _next_anon_seq(session: AsyncSession, event_id: int) -> int:
    """Следующий номер анонима; строка события блокируется от гонок."""
    await session.execute(
        select(models.Event.id).where(models.Event.id == event_id).with_for_update()
    )
    current = await session.scalar(
        select(func.coalesce(func.max(models.Registration.anon_seq), 0)).where(
            models.Registration.event_id == event_id
        )
    )
    return int(current or 0) + 1


async def _find_or_create_player(
    session: AsyncSession, data: RegistrationIn
) -> models.Player:
    """Находит игрока по tg_id или нику, иначе создаёт зарегистрированного."""
    nick_raw = data.player.nick or data.player.name
    nick = clean_nick(nick_raw) if nick_raw else None
    slug = nick_slug(nick) if nick else None
    # ``name`` — подсказка из Telegram, ``nick`` — явный выбор игрока. Существующий
    # профиль подсказкой не переименовываем: иначе повторный вход в бота затирал бы ник.
    explicit_nick = data.player.nick is not None
    hint_only = not explicit_nick

    player: models.Player | None = None
    if data.player.tg_id is not None:
        player = await session.scalar(
            select(models.Player).where(models.Player.tg_id == data.player.tg_id)
        )

    if player is not None and hint_only and player.nick_display:
        nick = None
        slug = None

    if nick and not slug:
        raise DomainError(422, "ник должен содержать буквы или цифры")
    if data.player.tg_id is None and nick is None and player is None:
        raise DomainError(422, "нужен player.tg_id или player.nick")

    by_slug: models.Player | None = None
    if slug is not None:
        by_slug = await session.scalar(
            select(models.Player).where(models.Player.nick_slug == slug)
        )

    if player is not None and by_slug is not None and by_slug.id != player.id:
        raise DomainError(409, f"ник уже занят: {by_slug.nick_display}")

    if player is None and by_slug is not None:
        if data.player.tg_id is not None and by_slug.tg_id not in (None, data.player.tg_id):
            raise DomainError(409, f"ник уже занят: {by_slug.nick_display}")
        player = by_slug

    if player is None:
        player = models.Player(
            tg_id=data.player.tg_id,
            kind="registered",
            nick_display=nick,
            nick_slug=slug,
        )
        session.add(player)
        await session.flush()
        return player

    if data.player.tg_id is not None and player.tg_id is None:
        player.tg_id = data.player.tg_id
    if nick is not None and player.nick_display != nick:
        if player.nick_slug == slug:
            player.nick_display = nick
        elif slug is not None and by_slug is None:
            player.nick_display = nick
            player.nick_slug = slug
        else:
            raise DomainError(409, "ник уже занят другим игроком")
    await session.flush()
    return player


async def _create_guest(
    session: AsyncSession, event: models.Event, data: RegistrationIn
) -> models.Registration:
    """Гость: отдельная сущность players(kind=guest), без tg_id и без slug.

    Имя необязательно: без него гость в посте показывается как «+1».
    """
    host: models.Player | None = None
    if data.guest_of_tg_id is not None:
        host = await session.scalar(
            select(models.Player).where(models.Player.tg_id == data.guest_of_tg_id)
        )
        if host is None:
            raise DomainError(422, f"пригласивший с tg_id {data.guest_of_tg_id} не найден")

    nick_raw = data.player.nick or data.player.name
    nick = clean_nick(nick_raw) if nick_raw else None

    player = models.Player(
        kind="guest",
        tg_id=None,
        nick_display=nick,
        nick_slug=None,
        guest_of_player_id=host.id if host is not None else None,
    )
    session.add(player)
    await session.flush()

    reg = models.Registration(
        event_id=event.id,
        player_id=player.id,
        is_anonymous=False,
        display_snapshot=nick,
        source=data.source or "guest",
        status="registered",
        table_no=_check_table(event, data.table_no),
        arrival_time=data.arrival_time,
    )
    session.add(reg)
    await session.flush()
    return reg


async def create_anonymous(
    session: AsyncSession, event: models.Event, data: RegistrationIn
) -> models.Registration:
    """Аноним: только строка участия, подпись «Аноним N», без игрока и рейтинга."""
    seq = await _next_anon_seq(session, event.id)
    reg = models.Registration(
        event_id=event.id,
        player_id=None,
        is_anonymous=True,
        display_snapshot=f"Аноним {seq}",
        anon_seq=seq,
        source=data.source or "anonymous",
        status="registered",
        table_no=_check_table(event, data.table_no),
        # Время прибытия у анонима не спрашивают: строка остаётся без отметки.
        arrival_time=None,
    )
    session.add(reg)
    await session.flush()
    return reg


async def register(
    session: AsyncSession, event: models.Event, data: RegistrationIn
) -> tuple[models.Registration, bool]:
    """Регистрирует участника. Возвращает (регистрация, создана_ли_новая)."""
    if data.kind == "anonymous":
        reg = await create_anonymous(session, event, data)
        await touch_players_post(session, event.id)
        return reg, True

    if data.kind == "guest":
        reg = await _create_guest(session, event, data)
        await touch_players_post(session, event.id)
        return reg, True

    player = await _find_or_create_player(session, data)
    reg = await session.scalar(
        select(models.Registration).where(
            models.Registration.event_id == event.id,
            models.Registration.player_id == player.id,
        )
    )
    table_no = _check_table(event, data.table_no)
    if reg is not None:
        reg.status = "registered"
        # Ник мог смениться (явный выбор в боте) — пост должен показывать актуальный.
        if player.nick_display and reg.display_snapshot != player.nick_display:
            reg.display_snapshot = player.nick_display
        if reg.table_no != table_no:
            reg.table_no = table_no
        if data.arrival_time is not None:
            reg.arrival_time = data.arrival_time
        await touch_players_post(session, event.id)
        return reg, False

    reg = models.Registration(
        event_id=event.id,
        player_id=player.id,
        is_anonymous=False,
        display_snapshot=player.nick_display,
        source=data.source or "admin",
        status="registered",
        table_no=table_no,
        arrival_time=data.arrival_time,
    )
    session.add(reg)
    await session.flush()
    await touch_players_post(session, event.id)
    return reg, True


async def registration_of(
    session: AsyncSession, event: models.Event, registration_id: int
) -> models.Registration:
    reg = await session.scalar(
        select(models.Registration).where(
            models.Registration.id == registration_id,
            models.Registration.event_id == event.id,
        )
    )
    if reg is None:
        raise DomainError(404, f"регистрация {registration_id} не найдена")
    return reg


async def update_registration(
    session: AsyncSession,
    event: models.Event,
    registration_id: int,
    *,
    table_no: int | None,
    arrival_time: str | None,
) -> models.Registration:
    """Уточняет стол и время прибытия уже созданной регистрации (шаг бота)."""
    reg = await registration_of(session, event, registration_id)
    if reg.status != "registered":
        raise DomainError(409, "регистрация отменена")
    if table_no is not None:
        reg.table_no = _check_table(event, table_no)
    if arrival_time is not None:
        reg.arrival_time = arrival_time
    await session.flush()
    await touch_players_post(session, event.id)
    return reg


async def cancel_registration(
    session: AsyncSession, event: models.Event, registration_id: int
) -> models.Registration:
    """Отмена — смена статуса, а не удаление: история участия остаётся."""
    reg = await registration_of(session, event, registration_id)
    if reg.status != "cancelled":
        reg.status = "cancelled"
        await session.flush()
        await touch_players_post(session, event.id)
    return reg


# --------------------------------------------------------------------------- #
# Очередь отправки
# --------------------------------------------------------------------------- #


async def pending_outbox(session: AsyncSession, limit: int) -> list[models.Outbox]:
    stmt = (
        select(models.Outbox)
        .where(
            models.Outbox.status == "pending",
            models.Outbox.available_at <= func.clock_timestamp(),
        )
        .order_by(models.Outbox.available_at, models.Outbox.id)
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def outbox_row(session: AsyncSession, outbox_id: int) -> models.Outbox:
    row = await session.get(models.Outbox, outbox_id)
    if row is None:
        raise DomainError(404, f"строка outbox {outbox_id} не найдена")
    return row


async def mark_sent(
    session: AsyncSession,
    outbox_id: int,
    message_id: int | None,
    photo_message_id: int | None = None,
) -> models.Outbox:
    """Строка отправлена: статус sent, номера сообщений пишутся и в publications.

    ``photo_message_id`` заполняется, когда фото ушло отдельным сообщением:
    номер едет в payload рядом с ``message_id`` (его читает снятие поста) и в
    ``publications.photo_message_id``. Выбор публикации — прежний: по событию
    строки outbox либо по ``publication_id`` из payload (контент-пост).
    """
    row = await outbox_row(session, outbox_id)
    row.status = "sent"
    row.attempts += 1
    row.last_error = None
    if message_id is not None:
        row.payload = {**row.payload, "message_id": message_id}
    if photo_message_id is not None:
        row.payload = {**row.payload, "photo_message_id": photo_message_id}
    if message_id is not None or photo_message_id is not None:
        values: dict[str, Any] = {"updated_at": func.clock_timestamp()}
        if message_id is not None:
            values["message_id"] = message_id
        if photo_message_id is not None:
            values["photo_message_id"] = photo_message_id
        publication_id = row.payload.get("publication_id")
        if row.event_id is not None:
            await session.execute(
                update(models.Publication)
                .where(
                    models.Publication.event_id == row.event_id,
                    models.Publication.target_id == row.target_id,
                    models.Publication.kind == row.kind,
                )
                .values(**values)
            )
        elif isinstance(publication_id, int):
            # Контент-пост: публикация названа прямо в payload, события у неё нет.
            await session.execute(
                update(models.Publication)
                .where(models.Publication.id == publication_id)
                .values(**values)
            )
    await session.flush()
    return row


async def mark_failed(session: AsyncSession, outbox_id: int, error: str) -> models.Outbox:
    """Строка не отправилась: статус failed и текст ошибки для разбора."""
    row = await outbox_row(session, outbox_id)
    row.status = "failed"
    row.attempts += 1
    row.last_error = error[:1000]
    await session.flush()
    return row


# --------------------------------------------------------------------------- #
# Контент-посты: свободный текст без шаблона
# --------------------------------------------------------------------------- #

CONTENT_KIND = "content"
CONTENT_DELETE_KIND = "content_delete"
# Окно склейки правок: несколько PUT подряд дают одну правку сообщения. Поллер
# просыпается раз в 1 с, поэтому «PUT → текст в канале» укладывается в 3 с с
# запасом (живой замер: 1.5–2.9 с, включая ответ Telegram на editMessageText).
CONTENT_EDIT_DEBOUNCE_SECONDS = 0.3


async def _lock_content_post(session: AsyncSession, post_id: int) -> models.ContentPost:
    """Пост под блокировкой строки: параллельные PUT/DELETE не разъедутся."""
    post = await session.scalar(
        select(models.ContentPost)
        .where(models.ContentPost.id == post_id)
        .with_for_update()
    )
    if post is None:
        raise DomainError(404, f"пост {post_id} не найден")
    return post


def _post_link(username: str | None, message_id: int | None) -> str | None:
    """Ссылка на сообщение: канал должен быть публичным, иначе ссылки нет."""
    if not username or message_id is None:
        return None
    return f"https://t.me/{username}/{message_id}"


def _content_payload(
    post: models.ContentPost,
    target: models.Target,
    message_id: int | None,
    photo: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Payload строки outbox: сам текст и всё, что нужно боту для отправки/правки."""
    payload: dict[str, Any] = {
        "text": post.text,
        "kind": CONTENT_KIND,
        "target_id": target.id,
        "post_id": post.id,
        "publication_id": post.publication_id,
        "thread_id": target.topic_id,
    }
    if message_id is not None:
        payload["message_id"] = message_id
    if photo is not None:
        payload["photo"] = photo
    return payload


async def _pending_content_row(
    session: AsyncSession, post_id: int
) -> models.Outbox | None:
    """Ещё не отправленная строка этого поста: её и обновляет дебаунс правки."""
    return await session.scalar(
        select(models.Outbox)
        .where(
            models.Outbox.kind == CONTENT_KIND,
            models.Outbox.status == "pending",
            models.Outbox.payload["post_id"].astext == str(post_id),
        )
        .order_by(models.Outbox.id.desc())
        .limit(1)
        .with_for_update()
    )


async def create_content_post(
    session: AsyncSession, data: ContentPostIn, *, author_tg_id: int
) -> tuple[models.ContentPost, models.Outbox]:
    """Создать пост свободным текстом и поставить его в очередь отправки.

    Рендер не применяется: текст уходит в Telegram ровно таким, каким пришёл.
    Публикация создаётся сразу (``kind='content'``, ``event_id IS NULL``) —
    ``content_posts.publication_id`` заполнен с первой секунды, а ``message_id``
    дописывается, когда бот отметит строку outbox отправленной.
    """
    target = await get_target(session, data.target_id)
    if not target.is_active:
        raise DomainError(409, f"цель {target.id} неактивна")
    if data.event_id is not None:
        await get_event(session, data.event_id)
    cover: models.Media | None = None
    if data.cover_media_id is not None:
        cover = await session.get(models.Media, data.cover_media_id)
        if cover is None:
            raise DomainError(
                422,
                f"обложка {data.cover_media_id} не найдена: сначала загрузите "
                "файл в POST /api/media",
            )

    publication = models.Publication(
        event_id=None,
        target_id=target.id,
        kind=CONTENT_KIND,
        thread_id=target.topic_id,
        rendered_hash=render_hash(data.text),
        updated_at=func.clock_timestamp(),
    )
    session.add(publication)
    await session.flush()

    post = models.ContentPost(
        event_id=data.event_id,
        target_id=target.id,
        text=data.text,
        author_tg_id=author_tg_id,
        status="published",
        publication_id=publication.id,
        cover_media_id=data.cover_media_id,
    )
    session.add(post)
    await session.flush()

    row = models.Outbox(
        event_id=None,
        target_id=target.id,
        chat_id=target.chat_id,
        kind=CONTENT_KIND,
        payload=_content_payload(post, target, None, photo_payload(cover)),
        available_at=func.clock_timestamp(),
        status="pending",
    )
    session.add(row)
    await session.flush()
    return post, row


async def update_content_post(
    session: AsyncSession, post_id: int, text: str
) -> tuple[models.ContentPost, models.Outbox | None]:
    """Новый текст поста: правка уходит в outbox с дебаунсом.

    Второй аргумент — None, если текст совпал с текущим: править и аудировать
    нечего. Повторные PUT схлопываются в одну строку outbox этого поста.
    """
    post = await _lock_content_post(session, post_id)
    if post.status != "published":
        raise DomainError(409, "пост снят: правка недоступна")
    if post.text == text:
        return post, None

    post.text = text
    post.updated_at = func.clock_timestamp()
    target = await get_target(session, post.target_id)
    publication = (
        await session.get(models.Publication, post.publication_id)
        if post.publication_id is not None
        else None
    )
    message_id = publication.message_id if publication is not None else None
    if publication is not None:
        publication.rendered_hash = render_hash(text)
        publication.updated_at = func.clock_timestamp()
    # Обложка правкой не меняется, но в payload правки она нужна: бот по ней
    # выбирает editMessageCaption (подпись) или editMessageText (отдельный текст).
    cover = (
        await session.get(models.Media, post.cover_media_id)
        if post.cover_media_id is not None
        else None
    )

    debounce = func.clock_timestamp() + func.make_interval(
        0, 0, 0, 0, 0, 0, CONTENT_EDIT_DEBOUNCE_SECONDS
    )
    payload = _content_payload(post, target, message_id, photo_payload(cover))
    # Режим публикации: если фото ушло отдельным сообщением, бот правит только
    # текст (editMessageText), иначе — подпись фото (editMessageCaption).
    if publication is not None and publication.photo_message_id is not None:
        payload["photo_message_id"] = publication.photo_message_id
    row = await _pending_content_row(session, post.id)
    if row is None:
        row = models.Outbox(
            event_id=None,
            target_id=target.id,
            chat_id=target.chat_id,
            kind=CONTENT_KIND,
            payload=payload,
            available_at=debounce,
            status="pending",
        )
        session.add(row)
    else:
        row.chat_id = target.chat_id
        row.payload = payload
        row.available_at = debounce
        row.status = "pending"
        row.attempts = 0
        row.last_error = None
    await session.flush()
    return post, row


async def delete_content_post(
    session: AsyncSession, post_id: int
) -> tuple[models.ContentPost, models.Outbox | None]:
    """Снять пост: статус deleted и удаление сообщения в канале.

    Идемпотентно: повторный вызов ничего не меняет и второй строки не создаёт.
    Если сообщение ещё не отправлено, удалять нечего — неотправленная строка
    outbox отменяется, чтобы бот не прислал пост после снятия.
    """
    post = await _lock_content_post(session, post_id)
    if post.status == "deleted":
        return post, None

    post.status = "deleted"
    post.updated_at = func.clock_timestamp()
    await session.execute(
        update(models.Outbox)
        .where(
            models.Outbox.kind == CONTENT_KIND,
            models.Outbox.status == "pending",
            models.Outbox.payload["post_id"].astext == str(post.id),
        )
        .values(
            status="failed",
            attempts=models.Outbox.attempts + 1,
            last_error="отменено: пост снят до отправки",
        )
    )

    target = await get_target(session, post.target_id)
    publication = (
        await session.get(models.Publication, post.publication_id)
        if post.publication_id is not None
        else None
    )
    message_id = publication.message_id if publication is not None else None
    if message_id is None:
        await session.flush()
        return post, None

    payload: dict[str, Any] = {
        "kind": CONTENT_DELETE_KIND,
        "target_id": target.id,
        "post_id": post.id,
        "publication_id": post.publication_id,
        "message_id": message_id,
    }
    # Фото ушло отдельным сообщением — его номер бот тоже должен удалить.
    if publication is not None and publication.photo_message_id is not None:
        payload["photo_message_id"] = publication.photo_message_id
    row = models.Outbox(
        event_id=None,
        target_id=target.id,
        chat_id=target.chat_id,
        kind=CONTENT_DELETE_KIND,
        payload=payload,
        available_at=func.clock_timestamp(),
        status="pending",
    )
    session.add(row)
    await session.flush()
    return post, row


async def content_posts_list(
    session: AsyncSession,
    *,
    date_from: datetime | None,
    date_to: datetime | None,
    author_tg_id: int | None,
    limit: int,
    post_id: int | None = None,
) -> list[dict[str, Any]]:
    """Посты окна создания с автором и ссылкой на сообщение.

    Имя автора берётся из ``staff`` (если автор — сотрудник), иначе из профиля
    игрока по tg_id. Нет ни того, ни другого — остаётся только ``tg_id``.
    """
    stmt = (
        select(
            models.ContentPost,
            models.Target.username,
            models.Publication.message_id,
            models.Media,
        )
        .outerjoin(models.Target, models.ContentPost.target_id == models.Target.id)
        .outerjoin(
            models.Publication, models.ContentPost.publication_id == models.Publication.id
        )
        .outerjoin(models.Media, models.ContentPost.cover_media_id == models.Media.id)
        .order_by(models.ContentPost.created_at, models.ContentPost.id)
        .limit(limit)
    )
    if post_id is not None:
        stmt = stmt.where(models.ContentPost.id == post_id)
    if date_from is not None:
        stmt = stmt.where(models.ContentPost.created_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(models.ContentPost.created_at <= date_to)
    if author_tg_id is not None:
        stmt = stmt.where(models.ContentPost.author_tg_id == author_tg_id)
    rows = list((await session.execute(stmt)).all())

    author_ids = {post.author_tg_id for post, _username, _message_id, _media in rows}
    names: dict[int, str] = {}
    if author_ids:
        staff_rows = await session.execute(
            select(models.Staff.tg_id, models.Staff.name).where(
                models.Staff.tg_id.in_(author_ids)
            )
        )
        names.update({int(tg_id): name for tg_id, name in staff_rows})
        player_rows = await session.execute(
            select(models.Player.tg_id, models.Player.nick_display).where(
                models.Player.tg_id.in_(set(author_ids) - set(names)),
                models.Player.kind == "registered",
                models.Player.nick_display.is_not(None),
            )
        )
        names.update({int(tg_id): nick for tg_id, nick in player_rows})

    return [
        {
            "id": post.id,
            "event_id": post.event_id,
            "target_id": post.target_id,
            "text": post.text,
            "author_tg_id": post.author_tg_id,
            "author": {"tg_id": post.author_tg_id, "name": names.get(post.author_tg_id)},
            "status": post.status,
            "publication_id": post.publication_id,
            "message_id": message_id,
            "link": _post_link(username, message_id),
            "cover": media_view(media),
            "created_at": post.created_at,
            "updated_at": post.updated_at,
        }
        for post, username, message_id, media in rows
    ]


async def content_post_view(
    session: AsyncSession, post_id: int
) -> dict[str, Any]:
    """Один пост в том же виде, что и в списке.

    Читается заново запросом, а не из памяти: после flush с ``clock_timestamp()``
    часть полей помечена просроченной, и обращение к ним в async-коде упало бы.
    """
    rows = await content_posts_list(
        session,
        date_from=None,
        date_to=None,
        author_tg_id=None,
        limit=1,
        post_id=post_id,
    )
    if not rows:
        raise DomainError(404, f"пост {post_id} не найден")
    return rows[0]


# --------------------------------------------------------------------------- #
# Учёт партий: роли, партии и результаты
# --------------------------------------------------------------------------- #

# Одна десятая — шаг шкалы; значение приходит от админа, API только округляет
# до точности колонки NUMERIC(4,1), чтобы ответ совпадал с тем, что лежит в БД.
POINTS_QUANT = Decimal("0.1")


def _points(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return value.quantize(POINTS_QUANT, rounding=ROUND_HALF_UP)


async def create_role(
    session: AsyncSession, *, title: str, slug: str | None = None
) -> models.Role:
    """Завести роль: slug либо задан, либо транслитерируется из title."""
    cleaned_title = " ".join(title.split())
    if not cleaned_title:
        raise DomainError(422, "title роли не может быть пустым")
    cleaned_slug = slug or nick_slug(cleaned_title)
    if not cleaned_slug:
        raise DomainError(422, "не удалось получить slug роли из title — передайте slug")
    existing = await session.scalar(
        select(models.Role).where(models.Role.slug == cleaned_slug)
    )
    if existing is not None:
        raise DomainError(409, f"роль со slug {cleaned_slug} уже есть")
    role = models.Role(slug=cleaned_slug, title=cleaned_title, is_active=True)
    session.add(role)
    await session.flush()
    return role


async def list_roles(session: AsyncSession) -> list[models.Role]:
    """Все роли клуба по возрастанию id: сид, затем добавленные админом."""
    stmt = select(models.Role).order_by(models.Role.id)
    return list((await session.execute(stmt)).scalars().all())


async def get_game(session: AsyncSession, game_id: int) -> models.Game:
    game = await session.get(models.Game, game_id)
    if game is None:
        raise DomainError(404, f"партия {game_id} не найдена")
    return game


async def create_game(
    session: AsyncSession,
    event: models.Event,
    *,
    seq: int | None,
    seats_count: int,
) -> models.Game:
    """Создать партию; ``seq`` по умолчанию — следующий номер в событии."""
    if seq is None:
        last_seq = await session.scalar(
            select(func.coalesce(func.max(models.Game.seq), 0)).where(
                models.Game.event_id == event.id
            )
        )
        seq = int(last_seq or 0) + 1
    else:
        duplicate = await session.scalar(
            select(models.Game.id).where(
                models.Game.event_id == event.id, models.Game.seq == seq
            )
        )
        if duplicate is not None:
            raise DomainError(409, f"партия с номером {seq} у события уже есть")
    game = models.Game(
        event_id=event.id, seq=seq, seats_count=seats_count, status="draft"
    )
    session.add(game)
    await session.flush()
    return game


async def _participant_rows(
    session: AsyncSession, game_ids: list[int]
) -> dict[int, list[dict[str, Any]]]:
    """Участники партий с ролью, регистрацией и игроком — по порядку вставки."""
    if not game_ids:
        return {}
    stmt = (
        select(models.GameParticipant, models.Registration, models.Player, models.Role)
        .join(
            models.Registration,
            models.GameParticipant.registration_id == models.Registration.id,
        )
        .outerjoin(models.Player, models.Registration.player_id == models.Player.id)
        .join(models.Role, models.GameParticipant.role_id == models.Role.id)
        .where(models.GameParticipant.game_id.in_(game_ids))
        .order_by(models.GameParticipant.game_id, models.GameParticipant.id)
    )
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for participant, reg, player, role in (await session.execute(stmt)).all():
        grouped[participant.game_id].append(
            {
                "registration_id": participant.registration_id,
                "player_id": reg.player_id,
                "display": display_name(reg, player),
                "kind": registration_kind(reg, player),
                "is_anonymous": participant.is_anonymous,
                "role_slug": role.slug,
                "role_title": role.title,
                "team_result": participant.team_result,
                "points_win": participant.points_win,
                "points_skill": participant.points_skill,
                "penalty": participant.penalty,
            }
        )
    return grouped


def _game_view(game: models.Game, participants: list[dict[str, Any]]) -> dict[str, Any]:
    """Партия для ответа API: ``scored`` выводится из баллов, а не хранится."""
    return {
        "id": game.id,
        "event_id": game.event_id,
        "seq": game.seq,
        "seats_count": game.seats_count,
        "status": game.status,
        "created_at": game.created_at,
        "scored": any(item["points_win"] is not None for item in participants),
        "participants": participants,
    }


async def event_games(
    session: AsyncSession, event_id: int
) -> list[dict[str, Any]]:
    """Партии события по возрастанию номера вместе с участниками и scored."""
    stmt = (
        select(models.Game)
        .where(models.Game.event_id == event_id)
        .order_by(models.Game.seq, models.Game.id)
    )
    games = list((await session.execute(stmt)).scalars().all())
    grouped = await _participant_rows(session, [game.id for game in games])
    return [_game_view(game, grouped.get(game.id, [])) for game in games]


async def game_view(session: AsyncSession, game: models.Game) -> dict[str, Any]:
    """Одна партия в том же виде, что и в списке."""
    grouped = await _participant_rows(session, [game.id])
    return _game_view(game, grouped.get(game.id, []))


async def replace_results(
    session: AsyncSession, game: models.Game, items: list[GameResultIn]
) -> dict[str, Any]:
    """Идемпотентно заменить набор результатов партии в текущей транзакции.

    Проверки до удаления старых строк: чужая регистрация, неизвестная роль и
    повтор ``registration_id`` дают 422 и не портят сохранённый набор. Баллы
    отсутствующие в теле — NULL, ноль остаётся нулём. ``is_anonymous``
    копируется из регистрации, клиент на него не влияет.
    """
    reg_ids = [item.registration_id for item in items]
    if len(set(reg_ids)) != len(reg_ids):
        raise DomainError(422, "registration_id повторяется в наборе результатов")

    registrations: dict[int, models.Registration] = {}
    if reg_ids:
        rows = (
            await session.execute(
                select(models.Registration).where(models.Registration.id.in_(reg_ids))
            )
        ).scalars()
        registrations = {reg.id: reg for reg in rows}
    for reg_id in reg_ids:
        reg = registrations.get(reg_id)
        if reg is None:
            raise DomainError(422, f"регистрация {reg_id} не найдена")
        if reg.event_id != game.event_id:
            raise DomainError(
                422, f"регистрация {reg_id} относится к другому событию"
            )

    slugs = {item.role_slug for item in items}
    roles: dict[str, models.Role] = {}
    if slugs:
        role_rows = (
            await session.execute(
                select(models.Role).where(models.Role.slug.in_(slugs))
            )
        ).scalars()
        roles = {role.slug: role for role in role_rows}
    for slug in slugs:
        if slug not in roles:
            raise DomainError(422, f"неизвестная роль: {slug}")

    await session.execute(
        delete(models.GameParticipant).where(
            models.GameParticipant.game_id == game.id
        )
    )
    for item in items:
        reg = registrations[item.registration_id]
        session.add(
            models.GameParticipant(
                game_id=game.id,
                registration_id=item.registration_id,
                role_id=roles[item.role_slug].id,
                team_result=item.team_result,
                points_win=item.points_win,
                points_skill=_points(item.points_skill),
                penalty=_points(item.penalty),
                is_anonymous=reg.is_anonymous,
            )
        )
    # Партия без результатов остаётся черновиком; с результатами — played.
    game.status = "played" if items else "draft"
    await session.flush()
    return await game_view(session, game)


# --------------------------------------------------------------------------- #
# Статистика игрока: партии, победы, роли и баллы за период
# --------------------------------------------------------------------------- #

STATS_AVG_QUANT = Decimal("0.01")
STATS_RATE_QUANT = Decimal("0.1")


def _points_sum(rows: list[Any]) -> Decimal:
    """Сумма баллов, доп. баллов и штрафов по непустым значениям.

    NULL — «не выставлено», ноль — выставленный ноль: пустые слагаемые просто
    не участвуют, поэтому партия без баллов не добавляет ничего.
    """
    total = Decimal("0")
    for row in rows:
        if row.points_win is not None:
            total += Decimal(row.points_win)
        if row.points_skill is not None:
            total += Decimal(row.points_skill)
        if row.penalty is not None:
            total += Decimal(row.penalty)
    return total


async def player_stats(
    session: AsyncSession,
    tg_id: int,
    *,
    date_from: datetime | None,
    date_to: datetime,
) -> dict[str, Any]:
    """Статистика игрока за период — только по его собственным регистрациям.

    Период считается по дате записи партии (``games.created_at``): отдельной
    даты игры в схеме нет, а событие может быть заведено заранее. Гости и
    анонимы не считаются: строки берутся по регистрациям игрока с этим
    ``tg_id``, анонимные исключаются явно (у анонима player_id вообще NULL).
    """
    player = await session.scalar(
        select(models.Player).where(models.Player.tg_id == tg_id)
    )
    if player is None or player.kind != "registered":
        raise DomainError(404, "игрок с таким tg_id не найден")

    stmt = (
        select(
            models.Role.slug,
            models.Role.title,
            models.GameParticipant.team_result,
            models.GameParticipant.points_win,
            models.GameParticipant.points_skill,
            models.GameParticipant.penalty,
        )
        .join(
            models.Registration,
            models.GameParticipant.registration_id == models.Registration.id,
        )
        .join(models.Game, models.GameParticipant.game_id == models.Game.id)
        .join(models.Role, models.GameParticipant.role_id == models.Role.id)
        .where(
            models.Registration.player_id == player.id,
            models.Registration.is_anonymous.is_(False),
            models.Game.created_at <= date_to,
        )
        .order_by(models.Game.created_at, models.GameParticipant.id)
    )
    if date_from is not None:
        stmt = stmt.where(models.Game.created_at >= date_from)
    rows = list((await session.execute(stmt)).all())

    games = len(rows)
    wins = sum(1 for row in rows if row.team_result == "win")

    by_role: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = by_role.setdefault(
            row.slug, {"role_slug": row.slug, "title": row.title, "games": 0, "wins": 0}
        )
        bucket["games"] += 1
        if row.team_result == "win":
            bucket["wins"] += 1
    roles = sorted(by_role.values(), key=lambda item: (-item["games"], item["title"]))

    rated = [row for row in rows if row.points_win is not None]
    skills = [Decimal(row.points_skill) for row in rated if row.points_skill is not None]
    avg_skill = (
        (sum(skills) / Decimal(len(skills))).quantize(
            STATS_AVG_QUANT, rounding=ROUND_HALF_UP
        )
        if skills
        else None
    )
    win_rate = (
        (Decimal(wins) * 100 / Decimal(games)).quantize(
            STATS_RATE_QUANT, rounding=ROUND_HALF_UP
        )
        if games
        else Decimal("0.0")
    )

    return {
        "tg_id": tg_id,
        "nick": player.nick_display,
        "from_": date_from,
        "to": date_to,
        "games": games,
        "wins": wins,
        "win_rate": float(win_rate),
        "by_role": roles,
        "rated_games": len(rated),
        "avg_skill_points": None if avg_skill is None else float(avg_skill),
        "total_points": float(_points_sum(rows)),
    }
