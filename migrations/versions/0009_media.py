"""Медиа-хранилище обложек: таблица ``media`` и ссылки на неё.

Файл лежит на общем томе api и bot (``MEDIA_ROOT``), в БД — только метаданные и
относительный путь ``YYYY/MM/<sha256>.<ext>``. ``sha256`` UNIQUE даёт
дедупликацию: повторная загрузка тех же байтов возвращает существующую строку.

Обложка привязывается к событию (``events.cover_media_id``) и к контент-посту
(``content_posts.cover_media_id``). ``publications.photo_message_id`` хранит
номер фото-сообщения для случая, когда фото ушло отдельно от текста (подпись не
влезла в лимит Telegram).

Revision ID: 0009_media
Revises: 0008_readonly
Create Date: 2026-12-06 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_media"
down_revision: str | None = "0008_readonly"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "media",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("sha256", sa.CHAR(length=64), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "content_type IN ('image/jpeg', 'image/png', 'image/webp')",
            name="ck_media_content_type",
        ),
        sa.CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 10485760", name="ck_media_size_bytes"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sha256", name="uq_media_sha256"),
    )

    op.add_column("events", sa.Column("cover_media_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_events_cover_media", "events", "media", ["cover_media_id"], ["id"]
    )

    op.add_column(
        "content_posts", sa.Column("cover_media_id", sa.BigInteger(), nullable=True)
    )
    op.create_foreign_key(
        "fk_content_posts_cover_media",
        "content_posts",
        "media",
        ["cover_media_id"],
        ["id"],
    )

    op.add_column(
        "publications", sa.Column("photo_message_id", sa.BigInteger(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("publications", "photo_message_id")

    op.drop_constraint(
        "fk_content_posts_cover_media", "content_posts", type_="foreignkey"
    )
    op.drop_column("content_posts", "cover_media_id")

    op.drop_constraint("fk_events_cover_media", "events", type_="foreignkey")
    op.drop_column("events", "cover_media_id")

    op.drop_table("media")
