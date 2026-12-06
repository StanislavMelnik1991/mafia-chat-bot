"""Username цели публикации: ссылка на пост для расписания игрока.

Расписание в личке показывает ссылку ``https://t.me/<username>/<message_id>``,
поэтому цели нужен публичный username канала (у групп и приватных чатов его нет:
поле остаётся NULL, и бот пишет «пост готовится»).

Revision ID: 0004_target_username
Revises: 0003_club_style
Create Date: 2026-12-06 13:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_target_username"
down_revision: str | None = "0003_club_style"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("targets", sa.Column("username", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("targets", "username")
