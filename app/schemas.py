"""Pydantic-схемы внутреннего API."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

EventKind = Literal["tournament", "game_day"]
EventFormat = Literal["sport", "semisport", "city"]
RegistrationKind = Literal["registered", "guest", "anonymous"]
RegistrationSource = Literal["bot_dm", "admin", "guest", "anonymous"]


class EventCreate(BaseModel):
    """Тело POST /api/events."""

    title: str = Field(min_length=1, max_length=200)
    kind: EventKind
    format: EventFormat
    starts_at: datetime
    venue: str | None = Field(default=None, max_length=255)
    host_name: str | None = Field(default=None, max_length=120)
    capacity: int | None = None
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("starts_at")
    @classmethod
    def _future_and_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        if value <= datetime.now(UTC):
            raise ValueError("starts_at должен быть в будущем")
        return value

    @field_validator("capacity")
    @classmethod
    def _positive_capacity(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("capacity должен быть больше 0")
        return value


class EventOut(BaseModel):
    """Событие в ответах API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    kind: str
    format: str
    starts_at: datetime
    venue: str | None
    host_name: str | None
    capacity: int | None
    status: str
    notes: str | None
    created_at: datetime
    updated_at: datetime


class PublicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    target_id: int
    kind: str
    message_id: int | None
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
    created_at: datetime


class ParticipantsOut(BaseModel):
    total: int
    items: list[RegistrationOut]


class TargetCreate(BaseModel):
    """Тело POST /api/targets."""

    chat_id: int
    type: Literal["channel", "group"]
    title: str = Field(min_length=1, max_length=255)
    topic_id: int | None = None
    linked_chat_id: int | None = None


class TargetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    chat_id: int
    type: str
    title: str
    topic_id: int | None
    linked_chat_id: int | None
    is_active: bool
    created_at: datetime


class OutboxDoneIn(BaseModel):
    """Тело POST /api/outbox/{id}/done."""

    message_id: int | None = None


class OutboxFailIn(BaseModel):
    """Тело POST /api/outbox/{id}/fail."""

    error: str = Field(min_length=1, max_length=1000)
