"""Домен среза A: цели, события, игроки, регистрации, публикации, outbox.

Одна ревизия создаёт все шесть доменных таблиц вместе с ограничениями:
CHECK на перечисления, UNIQUE по идентичностям и одна строка outbox на пост.

Revision ID: 0002_domain
Revises: 0001_initial
Create Date: 2026-12-06 10:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_domain"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "targets",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("topic_id", sa.BigInteger(), nullable=True),
        sa.Column("linked_chat_id", sa.BigInteger(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("type IN ('channel', 'group')", name="ck_targets_type"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chat_id", name="uq_targets_chat_id"),
    )

    op.create_table(
        "events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("format", sa.String(length=32), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("venue", sa.String(length=255), nullable=True),
        sa.Column("host_name", sa.String(length=120), nullable=True),
        sa.Column("capacity", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("notes", sa.String(length=2000), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('tournament', 'game_day')", name="ck_events_kind"),
        sa.CheckConstraint(
            "format IN ('sport', 'semisport', 'city')", name="ck_events_format"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'registration_closed', 'done', 'cancelled')",
            name="ck_events_status",
        ),
        sa.CheckConstraint("capacity IS NULL OR capacity > 0", name="ck_events_capacity"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_events_starts_at", "events", ["starts_at"])

    op.create_table(
        "players",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("tg_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "kind", sa.String(length=16), server_default=sa.text("'registered'"), nullable=False
        ),
        sa.Column("nick_display", sa.String(length=64), nullable=True),
        sa.Column("nick_slug", sa.String(length=64), nullable=True),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'provisional'"), nullable=False
        ),
        sa.Column("guest_of_player_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('registered', 'guest')", name="ck_players_kind"),
        sa.CheckConstraint("status IN ('provisional', 'active')", name="ck_players_status"),
        sa.CheckConstraint(
            "kind <> 'guest' OR tg_id IS NULL", name="ck_players_guest_has_no_tg"
        ),
        sa.ForeignKeyConstraint(
            ["guest_of_player_id"], ["players.id"], name="fk_players_guest_of", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tg_id", name="uq_players_tg_id"),
        sa.UniqueConstraint("nick_slug", name="uq_players_nick_slug"),
    )

    op.create_table(
        "registrations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=False),
        sa.Column("player_id", sa.BigInteger(), nullable=True),
        sa.Column("is_anonymous", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("display_snapshot", sa.String(length=64), nullable=True),
        sa.Column("anon_seq", sa.Integer(), nullable=True),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'registered'"), nullable=False
        ),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("seat_no", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "is_anonymous = (player_id IS NULL)", name="ck_registrations_anonymous_player"
        ),
        sa.CheckConstraint(
            "status IN ('registered', 'cancelled')", name="ck_registrations_status"
        ),
        sa.CheckConstraint(
            "source IN ('bot_dm', 'admin', 'guest', 'anonymous')",
            name="ck_registrations_source",
        ),
        sa.CheckConstraint(
            "NOT is_anonymous OR (anon_seq IS NOT NULL"
            " AND display_snapshot = 'Аноним ' || anon_seq)",
            name="ck_registrations_anon_label",
        ),
        sa.CheckConstraint(
            "is_anonymous OR (player_id IS NOT NULL AND anon_seq IS NULL)",
            name="ck_registrations_player_or_anon",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"], ["events.id"], name="fk_registrations_event", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["player_id"], ["players.id"], name="fk_registrations_player", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", "player_id", name="uq_registrations_event_player"),
        sa.UniqueConstraint("event_id", "anon_seq", name="uq_registrations_event_anon_seq"),
    )
    op.create_index("ix_registrations_event_id", "registrations", ["event_id"])
    op.create_index(
        "ix_registrations_event_created", "registrations", ["event_id", "created_at"]
    )

    op.create_table(
        "publications",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=False),
        sa.Column("target_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.Column("thread_id", sa.BigInteger(), nullable=True),
        sa.Column("rendered_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('announce', 'players')", name="ck_publications_kind"),
        sa.ForeignKeyConstraint(
            ["event_id"], ["events.id"], name="fk_publications_event", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["target_id"], ["targets.id"], name="fk_publications_target", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "event_id", "target_id", "kind", name="uq_publications_event_target_kind"
        ),
    )

    op.create_table(
        "outbox",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=True),
        sa.Column("target_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("last_error", sa.String(length=1000), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('pending', 'sent', 'failed')", name="ck_outbox_status"),
        sa.ForeignKeyConstraint(
            ["event_id"], ["events.id"], name="fk_outbox_event", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", "target_id", "kind", name="uq_outbox_event_target_kind"),
    )
    op.create_index("ix_outbox_pending", "outbox", ["status", "available_at"])


def downgrade() -> None:
    op.drop_index("ix_outbox_pending", table_name="outbox")
    op.drop_table("outbox")
    op.drop_table("publications")
    op.drop_index("ix_registrations_event_created", table_name="registrations")
    op.drop_index("ix_registrations_event_id", table_name="registrations")
    op.drop_table("registrations")
    op.drop_table("players")
    op.drop_index("ix_events_starts_at", table_name="events")
    op.drop_table("events")
    op.drop_table("targets")
