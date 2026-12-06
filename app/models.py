"""Доменные модели среза A: цели, события, игроки, регистрации, публикации, outbox.

Схема описана в миграции ``0002_domain``; здесь — те же таблицы для ORM.
Ограничения (CHECK/UNIQUE) дублируются в БД, а не только в коде.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ARRAY,
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

TARGET_TYPES = ("channel", "group")
EVENT_KINDS = ("tournament", "game_day")
EVENT_FORMATS = ("sport", "semisport", "city")
EVENT_STATUSES = ("draft", "published", "registration_closed", "done", "cancelled")
PLAYER_KINDS = ("registered", "guest")
PLAYER_STATUSES = ("provisional", "active")
REGISTRATION_STATUSES = ("registered", "cancelled")
REGISTRATION_SOURCES = ("bot_dm", "admin", "guest", "anonymous")
PUBLICATION_KINDS = ("announce", "players", "content")
CONTENT_POST_STATUSES = ("published", "deleted")
# Обложки: что принимаем и в каком виде храним. Формат определяется по магическим
# байтам, поэтому список — ровно эти три типа (см. services.sniff_media).
MEDIA_CONTENT_TYPES = ("image/jpeg", "image/png", "image/webp")
# Предел размера файла зашит и в CHECK таблицы media, и в настройку MEDIA_MAX_BYTES.
MEDIA_SIZE_LIMIT = 10485760
# kind в outbox: announce/players — посты события, content — свободный текст,
# content_delete — снятие контент-поста (сообщение удаляется в канале).
OUTBOX_KINDS = ("announce", "players", "content", "content_delete")
OUTBOX_STATUSES = ("pending", "sent", "failed")
GAME_STATUSES = ("draft", "played")
TEAM_RESULTS = ("win", "lose", "na")
STAFF_ROLES = ("owner", "staff")
AUDIT_ROLES = ("service", "owner", "staff")


class Target(Base):
    """Куда публикуем: канал или группа (+ ветка форума, привязанный чат)."""

    __tablename__ = "targets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    # Публичный username канала без «@»: из него строится ссылка на пост в личке.
    # У групп и приватных чатов username нет — остаётся NULL.
    username: Mapped[str | None] = mapped_column(String(64))
    topic_id: Mapped[int | None] = mapped_column(BigInteger)
    linked_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    publications: Mapped[list["Publication"]] = relationship(back_populates="target")

    __table_args__ = (
        CheckConstraint("type IN ('channel', 'group')", name="ck_targets_type"),
    )


class Media(Base):
    """Загруженный файл обложки: содержимое на диске, здесь — метаданные и путь.

    ``path`` — путь относительно ``settings.media_root`` (``YYYY/MM/<sha256>.<ext>``):
    у api и bot один и тот же том, поэтому абсолютный корень в БД не хранится.
    ``sha256`` UNIQUE — дедупликация: повторная загрузка тех же байтов
    возвращает эту же строку и не кладёт второй файл.
    """

    __tablename__ = "media"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    @property
    def url(self) -> str:
        """Ссылка на скачивание: её отдают MediaOut и админка."""
        return f"/api/media/{self.id}"

    __table_args__ = (
        CheckConstraint(
            "content_type IN ('image/jpeg', 'image/png', 'image/webp')",
            name="ck_media_content_type",
        ),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 10485760", name="ck_media_size_bytes"
        ),
        UniqueConstraint("sha256", name="uq_media_sha256"),
    )


class Event(Base):
    """Событие: турнир или игровой день."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    format: Mapped[str] = mapped_column(String(32), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    venue: Mapped[str | None] = mapped_column(String(255))
    host_name: Mapped[str | None] = mapped_column(String(120))
    # Размер одного стола; ``table_capacities`` (если задан) уточняет каждый стол.
    capacity: Mapped[int | None] = mapped_column(Integer)
    tables_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    table_capacities: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    cta_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'draft'")
    )
    notes: Mapped[str | None] = mapped_column(String(2000))
    # Обложка события: файл в media. Менять можно только у draft (см. services).
    cover_media_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("media.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    registrations: Mapped[list["Registration"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )
    publications: Mapped[list["Publication"]] = relationship(back_populates="event")
    cover: Mapped["Media | None"] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint("kind IN ('tournament', 'game_day')", name="ck_events_kind"),
        CheckConstraint(
            "format IN ('sport', 'semisport', 'city')", name="ck_events_format"
        ),
        CheckConstraint(
            "status IN ('draft', 'published', 'registration_closed', 'done', 'cancelled')",
            name="ck_events_status",
        ),
        CheckConstraint("capacity IS NULL OR capacity > 0", name="ck_events_capacity"),
        CheckConstraint("tables_count > 0", name="ck_events_tables_count"),
        CheckConstraint(
            "table_capacities IS NULL"
            " OR (cardinality(table_capacities) = tables_count"
            " AND array_position(table_capacities, NULL) IS NULL)",
            name="ck_events_table_capacities",
        ),
        CheckConstraint("ends_at IS NULL OR ends_at > starts_at", name="ck_events_ends_at"),
        Index("ix_events_starts_at", "starts_at"),
    )


class Player(Base):
    """Игрок: зарегистрированный (tg_id + ник) или гость (kind=guest)."""

    __tablename__ = "players"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tg_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'registered'")
    )
    nick_display: Mapped[str | None] = mapped_column(String(64))
    nick_slug: Mapped[str | None] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'provisional'")
    )
    guest_of_player_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("players.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    guest_of: Mapped["Player | None"] = relationship(remote_side="Player.id")
    registrations: Mapped[list["Registration"]] = relationship(back_populates="player")

    __table_args__ = (
        CheckConstraint("kind IN ('registered', 'guest')", name="ck_players_kind"),
        CheckConstraint(
            "status IN ('provisional', 'active')", name="ck_players_status"
        ),
        CheckConstraint(
            "kind <> 'guest' OR tg_id IS NULL", name="ck_players_guest_has_no_tg"
        ),
    )


class Registration(Base):
    """Строка участия: игрок, гость или аноним внутри события."""

    __tablename__ = "registrations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("events.id", ondelete="CASCADE"), nullable=False
    )
    player_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("players.id", ondelete="SET NULL")
    )
    is_anonymous: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    display_snapshot: Mapped[str | None] = mapped_column(String(64))
    anon_seq: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'registered'")
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    seat_no: Mapped[int | None] = mapped_column(Integer)
    table_no: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    arrival_time: Mapped[str | None] = mapped_column(String(5))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    event: Mapped["Event"] = relationship(back_populates="registrations")
    player: Mapped["Player | None"] = relationship(back_populates="registrations")

    __table_args__ = (
        CheckConstraint(
            "is_anonymous = (player_id IS NULL)", name="ck_registrations_anonymous_player"
        ),
        CheckConstraint(
            "status IN ('registered', 'cancelled')", name="ck_registrations_status"
        ),
        CheckConstraint(
            "source IN ('bot_dm', 'admin', 'guest', 'anonymous')",
            name="ck_registrations_source",
        ),
        CheckConstraint("table_no > 0", name="ck_registrations_table_no"),
        CheckConstraint(
            "arrival_time IS NULL"
            " OR arrival_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'",
            name="ck_registrations_arrival_time",
        ),
        CheckConstraint(
            "NOT is_anonymous OR (anon_seq IS NOT NULL"
            " AND display_snapshot = 'Аноним ' || anon_seq)",
            name="ck_registrations_anon_label",
        ),
        CheckConstraint(
            "is_anonymous OR (player_id IS NOT NULL AND anon_seq IS NULL)",
            name="ck_registrations_player_or_anon",
        ),
        UniqueConstraint("event_id", "player_id", name="uq_registrations_event_player"),
        UniqueConstraint("event_id", "anon_seq", name="uq_registrations_event_anon_seq"),
        Index("ix_registrations_event_id", "event_id"),
        Index("ix_registrations_event_created", "event_id", "created_at"),
    )


class Publication(Base):
    """Пост события в конкретной цели: анонс или список участников."""

    __tablename__ = "publications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("events.id", ondelete="CASCADE"), nullable=False
    )
    target_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("targets.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    # Номер фото-сообщения, когда фото ушло отдельно от текста (подпись не влезла).
    photo_message_id: Mapped[int | None] = mapped_column(BigInteger)
    thread_id: Mapped[int | None] = mapped_column(BigInteger)
    rendered_hash: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    event: Mapped["Event"] = relationship(back_populates="publications")
    target: Mapped["Target"] = relationship(back_populates="publications")

    __table_args__ = (
        CheckConstraint("kind IN ('announce', 'players')", name="ck_publications_kind"),
        UniqueConstraint(
            "event_id", "target_id", "kind", name="uq_publications_event_target_kind"
        ),
    )


class ContentPost(Base):
    """Пост свободным текстом: без шаблона, автор фиксируется, статус — published/deleted.

    ``event_id`` необязателен: пост может быть про событие, а может быть просто
    объявлением. В Telegram пост живёт как ``publications`` с ``kind='content'``
    и ``event_id IS NULL`` — ссылка на неё в ``publication_id``. ``message_id``
    появляется после отправки через outbox, поэтому ``publication_id`` заполняется
    сразу, а номер сообщения — по факту ``outbox/done``.
    """

    __tablename__ = "content_posts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("events.id", ondelete="SET NULL")
    )
    target_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("targets.id", ondelete="CASCADE"), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    author_tg_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Колонка ``text`` перекрывает импортированный ``text()`` в теле класса, поэтому
    # server_default задан строками: SQLAlchemy подставляет их как текст SQL.
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="'published'"
    )
    publication_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("publications.id", ondelete="SET NULL"), unique=True
    )
    # Обложка поста: ставится только при создании, правкой не меняется.
    cover_media_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("media.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="clock_timestamp()"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="clock_timestamp()"
    )

    target: Mapped["Target"] = relationship()
    publication: Mapped["Publication | None"] = relationship()
    cover: Mapped["Media | None"] = relationship(lazy="raise_on_sql")

    __table_args__ = (
        CheckConstraint(
            "status IN ('published', 'deleted')", name="ck_content_posts_status"
        ),
        CheckConstraint("char_length(text) > 0", name="ck_content_posts_text_nonempty"),
        CheckConstraint("char_length(text) <= 4000", name="ck_content_posts_text_length"),
        Index("ix_content_posts_target_id", "target_id"),
        Index("ix_content_posts_author_created", "author_tg_id", "created_at"),
        Index("ix_content_posts_created_at", "created_at"),
    )


class Outbox(Base):
    """Очередь отправки: одна строка на пост, дебаунс через available_at."""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("events.id", ondelete="CASCADE")
    )
    target_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'")
    )
    last_error: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed')", name="ck_outbox_status"
        ),
        UniqueConstraint("event_id", "target_id", "kind", name="uq_outbox_event_target_kind"),
        Index("ix_outbox_pending", "status", "available_at"),
    )


class Role(Base):
    """Роль в партии: мирный, шериф, дон, мафия и добавленные админом.

    ``slug`` — машинный ключ (латиница), ``title`` — подпись для людей.
    """

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )

    __table_args__ = (UniqueConstraint("slug", name="uq_roles_slug"),)


class Game(Base):
    """Партия внутри события: номер по порядку и число мест."""

    __tablename__ = "games"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("events.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    seats_count: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'draft'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    __table_args__ = (
        CheckConstraint("status IN ('draft', 'played')", name="ck_games_status"),
        CheckConstraint("seq > 0", name="ck_games_seq"),
        CheckConstraint("seats_count > 0", name="ck_games_seats_count"),
        UniqueConstraint("event_id", "seq", name="uq_games_event_seq"),
        Index("ix_games_event_id", "event_id"),
    )


class GameParticipant(Base):
    """Результат участника в партии: роль, победа и баллы.

    Баллы NULL — «не выставлены», ноль — выставленный ноль; DEFAULT нет.
    ``is_anonymous`` копируется из регистрации: анонима сохраняем, но в
    статистику игрока он не попадает.
    """

    __tablename__ = "game_participants"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    game_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("games.id", ondelete="CASCADE"), nullable=False
    )
    registration_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("registrations.id", ondelete="CASCADE"), nullable=False
    )
    role_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("roles.id"), nullable=False
    )
    team_result: Mapped[str] = mapped_column(
        String(8), nullable=False, server_default=text("'na'")
    )
    points_win: Mapped[int | None] = mapped_column(Integer)
    points_skill: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    penalty: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    is_anonymous: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    __table_args__ = (
        CheckConstraint(
            "team_result IN ('win', 'lose', 'na')",
            name="ck_game_participants_team_result",
        ),
        CheckConstraint(
            "points_win IS NULL OR points_win BETWEEN 0 AND 10",
            name="ck_game_participants_points_win",
        ),
        CheckConstraint(
            "points_skill IS NULL OR points_skill BETWEEN -5 AND 5",
            name="ck_game_participants_points_skill",
        ),
        CheckConstraint(
            "penalty IS NULL OR penalty BETWEEN -10 AND 0",
            name="ck_game_participants_penalty",
        ),
        UniqueConstraint(
            "game_id", "registration_id", name="uq_game_participants_game_registration"
        ),
        Index("ix_game_participants_game_id", "game_id"),
    )


class Staff(Base):
    """Сотрудник клуба: человек с tg_id, именем и ролью owner|staff."""

    __tablename__ = "staff"

    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

    tokens: Mapped[list["ApiToken"]] = relationship(
        back_populates="staff", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("role IN ('owner', 'staff')", name="ck_staff_role"),
        CheckConstraint("length(btrim(name)) > 0", name="ck_staff_name"),
    )


class ApiToken(Base):
    """Токен сотрудника: в БД только SHA-256, сам токен показывается один раз.

    ``staff_id`` NULL — токен не привязан к человеку; права всё равно берутся
    из ``role``. Отзыв — ``revoked_at``, строку не удаляем ради истории.
    """

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    token_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    staff_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("staff.tg_id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    staff: Mapped[Staff | None] = relationship(back_populates="tokens")

    __table_args__ = (
        CheckConstraint("role IN ('owner', 'staff')", name="ck_api_tokens_role"),
        CheckConstraint("length(btrim(label)) > 0", name="ck_api_tokens_label"),
        UniqueConstraint("token_sha256", name="uq_api_tokens_token_sha256"),
        Index("ix_api_tokens_staff_id", "staff_id"),
    )


class AuditLog(Base):
    """Аудит: кто (роль и tg_id) что сделал с каким объектом.

    ``actor_tg_id`` — авторство из ``X-Actor-Tg-Id`` (или tg_id владельца
    токена), у сервисного токена обычно NULL. Внешнего ключа на staff нет:
    запись должна переживать удаление сотрудника.
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )
    actor_tg_id: Mapped[int | None] = mapped_column(BigInteger)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    object_type: Mapped[str] = mapped_column(String(32), nullable=False)
    object_id: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        Index("ix_audit_log_at", "at"),
        Index("ix_audit_log_actor_tg_id", "actor_tg_id"),
    )
