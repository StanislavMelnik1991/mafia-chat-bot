"""Учёт партий: роли, партии и результаты участников.

Рейтинговой считается партия, в которой игрокам выставили баллы: отдельного
флага у события нет. Баллы хранятся как NULL («не выставлены») или число;
ноль — выставленный ноль, поэтому DEFAULT у баллов нет.

Revision ID: 0005_accounting
Revises: 0004_target_username
Create Date: 2026-12-06 13:40:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_accounting"
down_revision: str | None = "0004_target_username"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEED_ROLES = (
    {"slug": "mirnyi", "title": "мирный"},
    {"slug": "sherif", "title": "шериф"},
    {"slug": "don", "title": "дон"},
    {"slug": "mafiya", "title": "мафия"},
)


def upgrade() -> None:
    roles = op.create_table(
        "roles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=64), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug", name="uq_roles_slug"),
    )
    op.bulk_insert(roles, [dict(item) for item in SEED_ROLES])

    op.create_table(
        "games",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("seats_count", sa.Integer(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('draft', 'played')", name="ck_games_status"),
        sa.CheckConstraint("seq > 0", name="ck_games_seq"),
        sa.CheckConstraint("seats_count > 0", name="ck_games_seats_count"),
        sa.ForeignKeyConstraint(
            ["event_id"], ["events.id"], name="fk_games_event", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", "seq", name="uq_games_event_seq"),
    )
    op.create_index("ix_games_event_id", "games", ["event_id"])

    op.create_table(
        "game_participants",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("game_id", sa.BigInteger(), nullable=False),
        sa.Column("registration_id", sa.BigInteger(), nullable=False),
        sa.Column("role_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "team_result",
            sa.String(length=8),
            server_default=sa.text("'na'"),
            nullable=False,
        ),
        sa.Column("points_win", sa.Integer(), nullable=True),
        sa.Column("points_skill", sa.Numeric(precision=4, scale=1), nullable=True),
        sa.Column("penalty", sa.Numeric(precision=4, scale=1), nullable=True),
        sa.Column(
            "is_anonymous", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.CheckConstraint(
            "team_result IN ('win', 'lose', 'na')",
            name="ck_game_participants_team_result",
        ),
        sa.CheckConstraint(
            "points_win IS NULL OR points_win BETWEEN 0 AND 10",
            name="ck_game_participants_points_win",
        ),
        sa.CheckConstraint(
            "points_skill IS NULL OR points_skill BETWEEN -5 AND 5",
            name="ck_game_participants_points_skill",
        ),
        sa.CheckConstraint(
            "penalty IS NULL OR penalty BETWEEN -10 AND 0",
            name="ck_game_participants_penalty",
        ),
        sa.ForeignKeyConstraint(
            ["game_id"], ["games.id"], name="fk_game_participants_game", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["registration_id"],
            ["registrations.id"],
            name="fk_game_participants_registration",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["role_id"], ["roles.id"], name="fk_game_participants_role"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "game_id", "registration_id", name="uq_game_participants_game_registration"
        ),
    )
    op.create_index("ix_game_participants_game_id", "game_participants", ["game_id"])


def downgrade() -> None:
    op.drop_index("ix_game_participants_game_id", table_name="game_participants")
    op.drop_table("game_participants")
    op.drop_index("ix_games_event_id", table_name="games")
    op.drop_table("games")
    op.drop_table("roles")
