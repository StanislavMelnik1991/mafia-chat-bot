"""Контент-посты: свободный текст без шаблона, публикация через outbox.

Таблица ``content_posts`` — сам пост (текст как есть, автор, статус). Связь с
Telegram идёт через ``publications``: у контент-поста своя строка с
``kind='content'`` и ``event_id IS NULL`` (события может не быть, а уникальность
``(event_id, target_id, kind)`` не должна мешать второму посту в ту же цель).
Поэтому у ``publications.event_id`` снимается NOT NULL и в CHECK добавляется
``content``. Outbox не меняется: новый kind живёт в существующих колонках,
номер поста и message_id едут в payload.

Revision ID: 0007_content_posts
Revises: 0006_actors
Create Date: 2026-12-06 16:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_content_posts"
down_revision: str | None = "0006_actors"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "content_posts",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=True),
        sa.Column("target_id", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("author_tg_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'published'"),
            nullable=False,
        ),
        sa.Column("publication_id", sa.BigInteger(), nullable=True),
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
        sa.CheckConstraint(
            "status IN ('published', 'deleted')", name="ck_content_posts_status"
        ),
        sa.CheckConstraint("char_length(text) > 0", name="ck_content_posts_text_nonempty"),
        sa.CheckConstraint(
            "char_length(text) <= 4000", name="ck_content_posts_text_length"
        ),
        sa.ForeignKeyConstraint(
            ["event_id"], ["events.id"], name="fk_content_posts_event", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["target_id"], ["targets.id"], name="fk_content_posts_target", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["publication_id"],
            ["publications.id"],
            name="fk_content_posts_publication",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("publication_id", name="uq_content_posts_publication_id"),
    )
    op.create_index("ix_content_posts_target_id", "content_posts", ["target_id"])
    op.create_index(
        "ix_content_posts_author_created", "content_posts", ["author_tg_id", "created_at"]
    )
    op.create_index("ix_content_posts_created_at", "content_posts", ["created_at"])

    # Публикация контент-поста: своего события у неё нет, kind — content.
    op.alter_column(
        "publications", "event_id", existing_type=sa.BigInteger(), nullable=True
    )
    op.drop_constraint("ck_publications_kind", "publications", type_="check")
    op.create_check_constraint(
        "ck_publications_kind",
        "publications",
        "kind IN ('announce', 'players', 'content')",
    )


def downgrade() -> None:
    # Строки контент-постов не переживают откат: у них нет event_id, а вернуть
    # NOT NULL можно только после их удаления.
    op.execute("DELETE FROM publications WHERE event_id IS NULL")
    op.drop_constraint("ck_publications_kind", "publications", type_="check")
    op.create_check_constraint(
        "ck_publications_kind", "publications", "kind IN ('announce', 'players')"
    )
    op.alter_column(
        "publications", "event_id", existing_type=sa.BigInteger(), nullable=False
    )

    op.drop_index("ix_content_posts_created_at", table_name="content_posts")
    op.drop_index("ix_content_posts_author_created", table_name="content_posts")
    op.drop_index("ix_content_posts_target_id", table_name="content_posts")
    op.drop_table("content_posts")
