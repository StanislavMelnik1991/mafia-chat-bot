"""Стиль клуба: столы, время прибытия, призыв и время окончания события.

Анонс и список участников склеиваются в один пост, поэтому у события появляются
``tables_count``, ``table_capacities``, ``cta_text`` и ``ends_at``. У регистрации
появляются ``table_no`` и ``arrival_time`` (формат HH:MM проверяется CHECK-ом).

Revision ID: 0003_club_style
Revises: 0002_domain
Create Date: 2026-12-06 11:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_club_style"
down_revision: str | None = "0002_domain"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "events", sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "events",
        sa.Column(
            "tables_count", sa.Integer(), server_default=sa.text("1"), nullable=False
        ),
    )
    op.add_column(
        "events",
        sa.Column(
            "table_capacities", postgresql.ARRAY(sa.Integer()), nullable=True
        ),
    )
    op.add_column("events", sa.Column("cta_text", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_events_tables_count", "events", "tables_count > 0"
    )
    op.create_check_constraint(
        "ck_events_table_capacities",
        "events",
        "table_capacities IS NULL"
        " OR (cardinality(table_capacities) = tables_count"
        " AND array_position(table_capacities, NULL) IS NULL)",
    )
    op.create_check_constraint(
        "ck_events_ends_at", "events", "ends_at IS NULL OR ends_at > starts_at"
    )

    op.add_column(
        "registrations",
        sa.Column("table_no", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    op.add_column(
        "registrations", sa.Column("arrival_time", sa.String(length=5), nullable=True)
    )
    op.create_check_constraint(
        "ck_registrations_table_no", "registrations", "table_no > 0"
    )
    op.create_check_constraint(
        "ck_registrations_arrival_time",
        "registrations",
        "arrival_time IS NULL"
        " OR arrival_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_registrations_arrival_time", "registrations", type_="check"
    )
    op.drop_constraint("ck_registrations_table_no", "registrations", type_="check")
    op.drop_column("registrations", "arrival_time")
    op.drop_column("registrations", "table_no")

    op.drop_constraint("ck_events_ends_at", "events", type_="check")
    op.drop_constraint("ck_events_table_capacities", "events", type_="check")
    op.drop_constraint("ck_events_tables_count", "events", type_="check")
    op.drop_column("events", "cta_text")
    op.drop_column("events", "table_capacities")
    op.drop_column("events", "tables_count")
    op.drop_column("events", "ends_at")
