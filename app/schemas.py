"""Pydantic-схемы внутреннего API."""

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EventKind = Literal["tournament", "game_day"]
EventFormat = Literal["sport", "semisport", "city"]
RegistrationKind = Literal["registered", "guest", "anonymous"]
RegistrationSource = Literal["bot_dm", "admin", "guest", "anonymous"]

ARRIVAL_TIME_RE = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,63}$")


def normalize_username(value: str | None) -> str | None:
    """Username канала без «@» и пробелов; пустая строка — это NULL."""
    if value is None:
        return None
    cleaned = str(value).strip().lstrip("@").strip()
    if not cleaned:
        return None
    if not USERNAME_RE.fullmatch(cleaned):
        raise ValueError("username канала: латиница, цифры и _, начинается с буквы")
    return cleaned


class EventCreate(BaseModel):
    """Тело POST /api/events."""

    title: str = Field(min_length=1, max_length=200)
    kind: EventKind
    format: EventFormat
    starts_at: datetime
    ends_at: datetime | None = None
    venue: str | None = Field(default=None, max_length=255)
    host_name: str | None = Field(default=None, max_length=120)
    capacity: int | None = None
    tables_count: int = 1
    table_capacities: list[int] | None = None
    cta_text: str | None = Field(default=None, max_length=2000)
    notes: str | None = Field(default=None, max_length=2000)
    # Обложка: id уже загруженного файла (POST /api/media). Проверка существования —
    # в сервисе: несуществующий id даёт 422 с текстом, а не 500 внешнего ключа.
    cover_media_id: int | None = Field(default=None, gt=0)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value

    @field_validator("starts_at")
    @classmethod
    def _future(cls, value: datetime) -> datetime:
        if value <= datetime.now(UTC):
            raise ValueError("starts_at должен быть в будущем")
        return value

    @field_validator("capacity")
    @classmethod
    def _positive_capacity(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("capacity должен быть больше 0")
        return value

    @field_validator("tables_count")
    @classmethod
    def _positive_tables(cls, value: int) -> int:
        if value < 1:
            raise ValueError("tables_count должен быть больше 0")
        return value

    @field_validator("table_capacities")
    @classmethod
    def _positive_table_capacities(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and any(item <= 0 for item in value):
            raise ValueError("размер стола должен быть больше 0")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "EventCreate":
        if self.ends_at is not None and self.ends_at <= self.starts_at:
            raise ValueError("ends_at должен быть позже starts_at")
        if self.table_capacities is not None:
            if len(self.table_capacities) != self.tables_count:
                raise ValueError("table_capacities должен совпадать по длине с tables_count")
        return self


class MediaOut(BaseModel):
    """Файл обложки в ответах API: метаданные и ссылка на скачивание."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sha256: str
    content_type: str
    size_bytes: int
    url: str


class EventOut(BaseModel):
    """Событие в ответах API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    kind: str
    format: str
    starts_at: datetime
    ends_at: datetime | None
    venue: str | None
    host_name: str | None
    capacity: int | None
    tables_count: int
    table_capacities: list[int] | None
    cta_text: str | None
    status: str
    notes: str | None
    cover: MediaOut | None = None
    created_at: datetime
    updated_at: datetime


class PublicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    target_id: int
    kind: str
    message_id: int | None
    photo_message_id: int | None = None
    thread_id: int | None
    rendered_hash: str | None
    updated_at: datetime


class EventDetail(EventOut):
    publications: list[PublicationOut] = Field(default_factory=list)


class PublishIn(BaseModel):
    """Тело POST /api/events/{id}/publish."""

    target_id: int


class OutboxOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int | None
    target_id: int
    chat_id: int
    kind: str
    payload: dict[str, Any]
    available_at: datetime
    attempts: int
    status: str
    last_error: str | None
    created_at: datetime


class PublishOut(BaseModel):
    event_id: int
    target_id: int
    status: str
    publications: list[PublicationOut]
    outbox: list[OutboxOut]


class PlayerIn(BaseModel):
    """Идентичность в теле регистрации."""

    tg_id: int | None = None
    nick: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=64)


class RegistrationIn(BaseModel):
    """Тело POST /api/events/{id}/registrations."""

    player: PlayerIn = Field(default_factory=PlayerIn)
    kind: RegistrationKind = "registered"
    guest_of_tg_id: int | None = None
    source: RegistrationSource | None = None
    table_no: int = Field(default=1, ge=1)
    arrival_time: str | None = None

    @field_validator("arrival_time")
    @classmethod
    def _arrival_time(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not re.fullmatch(ARRIVAL_TIME_RE, cleaned):
            raise ValueError("arrival_time должен быть в формате HH:MM")
        return cleaned


class RegistrationPatchIn(BaseModel):
    """Тело PATCH /api/events/{id}/registrations/{reg_id}: уточнение времени/стола."""

    table_no: int | None = Field(default=None, ge=1)
    arrival_time: str | None = None

    @field_validator("arrival_time")
    @classmethod
    def _arrival_time(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not re.fullmatch(ARRIVAL_TIME_RE, cleaned):
            raise ValueError("arrival_time должен быть в формате HH:MM")
        return cleaned


class PlayerBrief(BaseModel):
    """Связка tg_id ↔ ник: кто именно записался (объект ``player`` ответа).

    ``has_nick`` — у игрока заполнены nick_display/nick_slug, то есть ник уже
    известен и спрашивать его второй раз не нужно.
    """

    id: int
    tg_id: int | None
    nick: str | None
    display: str
    has_nick: bool


class RegistrationOut(BaseModel):
    id: int
    event_id: int
    player_id: int | None
    kind: str
    is_anonymous: bool
    display: str
    anon_seq: int | None
    status: str
    source: str
    seat_no: int | None
    table_no: int
    arrival_time: str | None
    created_at: datetime
    # None у анонима: строки players у него нет.
    player: PlayerBrief | None = None


class ParticipantsOut(BaseModel):
    total: int
    items: list[RegistrationOut]


class TargetCreate(BaseModel):
    """Тело POST /api/targets."""

    chat_id: int
    type: Literal["channel", "group"]
    title: str = Field(min_length=1, max_length=255)
    username: str | None = Field(default=None, max_length=64)
    topic_id: int | None = None
    linked_chat_id: int | None = None

    @field_validator("username")
    @classmethod
    def _username(cls, value: str | None) -> str | None:
        return normalize_username(value)


class TargetPatch(BaseModel):
    """Тело PATCH /api/targets/{id}: уточнить username, название или активность."""

    title: str | None = Field(default=None, min_length=1, max_length=255)
    username: str | None = Field(default=None, max_length=64)
    is_active: bool | None = None

    @field_validator("username")
    @classmethod
    def _username(cls, value: str | None) -> str | None:
        return normalize_username(value)


class TargetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    chat_id: int
    type: str
    title: str
    username: str | None
    topic_id: int | None
    linked_chat_id: int | None
    is_active: bool
    created_at: datetime


class SchedulePublicationOut(BaseModel):
    """Публикация события в терминах расписания: куда и каким сообщением."""

    target_id: int
    kind: str
    message_id: int | None
    thread_id: int | None
    username: str | None


class ScheduleEventOut(BaseModel):
    """Событие расписания: шапка поста, отметка записи и ссылки на публикации."""

    id: int
    title: str
    kind: str
    format: str
    starts_at: datetime
    ends_at: datetime | None
    venue: str | None
    host_name: str | None
    status: str
    registered: bool = False
    publications: list[SchedulePublicationOut] = Field(default_factory=list)


class ScheduleOut(BaseModel):
    """Ответ GET /api/events: события ближайшего окна по возрастанию начала."""

    items: list[ScheduleEventOut] = Field(default_factory=list)


class OutboxDoneIn(BaseModel):
    """Тело POST /api/outbox/{id}/done.

    ``photo_message_id`` — номер фото-сообщения, когда фото ушло отдельно от
    текста (подпись не влезла в лимит): пишется в ``publications`` и в payload.
    """

    message_id: int | None = None
    photo_message_id: int | None = Field(default=None, gt=0)


class OutboxFailIn(BaseModel):
    """Тело POST /api/outbox/{id}/fail."""

    error: str = Field(min_length=1, max_length=1000)


# --------------------------------------------------------------------------- #
# Учёт партий: роли, партии, результаты
# --------------------------------------------------------------------------- #

ROLE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
TeamResult = Literal["win", "lose", "na"]


class RoleCreate(BaseModel):
    """Тело POST /api/roles: подпись обязательна, slug можно задать явно."""

    title: str = Field(min_length=1, max_length=64)
    slug: str | None = Field(default=None, max_length=64)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("title роли не может быть пустым")
        return cleaned

    @field_validator("slug")
    @classmethod
    def _slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().casefold()
        if not ROLE_SLUG_RE.fullmatch(cleaned):
            raise ValueError("slug роли: латиница, цифры и _, начинается с буквы")
        return cleaned


class RoleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    title: str
    is_active: bool


class GameCreate(BaseModel):
    """Тело POST /api/events/{id}/games."""

    seq: int | None = Field(default=None, ge=1)
    seats_count: int = Field(ge=1, le=100)


class GameResultIn(BaseModel):
    """Результат одного участника в PUT /api/games/{id}/results.

    Отсутствующее поле баллов означает NULL («не выставлены»), ноль — выставленный
    ноль. ``is_anonymous`` в теле нет: он берётся из регистрации.
    """

    registration_id: int
    role_slug: str = Field(min_length=1, max_length=64)
    team_result: TeamResult = "na"
    points_win: int | None = Field(default=None, ge=0, le=10)
    points_skill: Decimal | None = Field(default=None, ge=-5, le=5)
    penalty: Decimal | None = Field(default=None, ge=-10, le=0)


class GameParticipantOut(BaseModel):
    """Участник партии в ответах API: роль, победа, баллы, признак анонима."""

    registration_id: int
    player_id: int | None
    display: str
    kind: str
    is_anonymous: bool
    role_slug: str
    role_title: str
    team_result: str
    points_win: int | None
    points_skill: float | None
    penalty: float | None


class GameOut(BaseModel):
    """Партия: шапка, участники и производный признак рейтинговой игры."""

    id: int
    event_id: int
    seq: int
    seats_count: int
    status: str
    created_at: datetime
    scored: bool
    participants: list[GameParticipantOut] = Field(default_factory=list)


class GamesOut(BaseModel):
    """Ответ GET /api/events/{id}/games: партии события по возрастанию номера."""

    event_id: int
    items: list[GameOut] = Field(default_factory=list)


class RoleStatsOut(BaseModel):
    """Роль игрока за период: сколько партий и сколько из них побед."""

    role_slug: str
    title: str
    games: int
    wins: int


class PlayerStatsOut(BaseModel):
    """Ответ GET /api/players/{tg_id}/stats.

    ``from`` — начало окна (None — всё время), ``to`` — конец окна. Период
    считается по дате записи партии (``games.created_at``): отдельной даты
    игры в схеме нет. ``win_rate`` — доля побед в процентах (5 из 12 → 41.7).
    ``rated_games`` — партии с выставленными баллами (``points_win`` не NULL),
    ``avg_skill_points`` — средний доп. балл по ним (NULL, если навык нигде не
    выставлен), ``total_points`` — сумма непустых баллов, доп. баллов и штрафов.
    Гости и анонимы в счёт не идут.
    """

    model_config = ConfigDict(populate_by_name=True)

    tg_id: int
    nick: str | None
    from_: datetime | None = Field(default=None, alias="from")
    to: datetime
    games: int
    wins: int
    win_rate: float
    by_role: list[RoleStatsOut] = Field(default_factory=list)
    rated_games: int
    avg_skill_points: float | None
    total_points: float


# --------------------------------------------------------------------------- #
# Контент-посты: свободный текст
# --------------------------------------------------------------------------- #

CONTENT_TEXT_MAX = 4000


class ContentPostIn(BaseModel):
    """Тело POST /api/posts: текст уходит в канал как есть, без рендера.

    ``author_tg_id`` можно не передавать: тогда автором становится актор из
    ``X-Actor-Tg-Id`` (или владелец токена). Это нужно инструментам, которые
    берут tg_id из сессии и не дают подменить автора параметром.
    """

    target_id: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=CONTENT_TEXT_MAX)
    event_id: int | None = Field(default=None, gt=0)
    author_tg_id: int | None = Field(default=None, gt=0)
    # Обложка ставится только при создании поста: правкой её не меняем (см. ниже).
    cover_media_id: int | None = Field(default=None, gt=0)

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        # Текст не нормализуем: «как есть» важно для автора. Пустой и пробельный
        # Telegram не примет, поэтому такой запрос отклоняем сразу.
        if not value.strip():
            raise ValueError("текст поста не может быть пустым")
        return value


class ContentPostPatchIn(BaseModel):
    """Тело PUT /api/posts/{id}: новый текст целиком.

    Обложку правкой не меняем: ``cover_media_id`` в теле — 422. Так у бота и
    админки нет пути «молча подменить фото уже опубликованного поста».
    """

    text: str = Field(min_length=1, max_length=CONTENT_TEXT_MAX)
    cover_media_id: int | None = Field(default=None, gt=0)

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("текст поста не может быть пустым")
        return value

    @model_validator(mode="after")
    def _cover_not_editable(self) -> "ContentPostPatchIn":
        # model_fields_set различает «поле не передали» и «передали null»:
        # обложку нельзя ни поставить, ни снять правкой.
        if "cover_media_id" in self.model_fields_set:
            raise ValueError(
                "обложку поста правкой не меняем: cover_media_id задаётся только "
                "при создании поста"
            )
        return self


class ContentPostAuthor(BaseModel):
    """Автор поста: tg_id и человекочитаемое имя, если оно известно."""

    tg_id: int
    name: str | None = None


class ContentPostOut(BaseModel):
    """Пост в ответах API: текст, автор, статус и ссылка на сообщение в канале."""

    id: int
    event_id: int | None
    target_id: int
    text: str
    author_tg_id: int
    author: ContentPostAuthor
    status: str
    publication_id: int | None
    message_id: int | None
    link: str | None
    cover: MediaOut | None = None
    created_at: datetime
    updated_at: datetime


class ContentPostsOut(BaseModel):
    """Ответ GET /api/posts: посты окна по возрастанию создания."""

    items: list[ContentPostOut] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Акторы: сотрудники и токены (управление — только owner)
# --------------------------------------------------------------------------- #

StaffRole = Literal["owner", "staff"]


class StaffIn(BaseModel):
    """Тело POST /api/staff: карточка сотрудника (создать или обновить)."""

    tg_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=200)
    role: StaffRole
    active: bool = True

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("имя сотрудника не может быть пустым")
        return cleaned


class StaffPatch(BaseModel):
    """Тело PATCH /api/staff/{tg_id}: точечное изменение полей."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    role: StaffRole | None = None
    active: bool | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("имя сотрудника не может быть пустым")
        return cleaned


class StaffOut(BaseModel):
    """Сотрудник в ответах API."""

    model_config = ConfigDict(from_attributes=True)

    tg_id: int
    name: str
    role: str
    active: bool
    created_at: datetime


class ApiTokenIn(BaseModel):
    """Тело POST /api/tokens: роль, подпись и необязательная привязка к staff."""

    role: StaffRole
    label: str = Field(min_length=1, max_length=200)
    staff_id: int | None = Field(default=None, gt=0)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("подпись токена не может быть пустой")
        return cleaned


class ApiTokenOut(BaseModel):
    """Токен без секрета: hash и открытое значение наружу не отдаются."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    label: str
    staff_id: int | None
    created_at: datetime
    revoked_at: datetime | None


class ApiTokenCreated(ApiTokenOut):
    """Ответ POST /api/tokens: единственный раз, когда виден открытый токен."""

    token: str
