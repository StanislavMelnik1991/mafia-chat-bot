"""initial empty revision

Пустая стартовая ревизия: доменные таблицы (события/игроки) появятся
в следующих задачах отдельными ревизиями.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-06 10:00:00.000000

"""
from collections.abc import Sequence

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Схема пока пустая — ревизия только фиксирует точку отсчёта."""


def downgrade() -> None:
    """Откатывать нечего."""
