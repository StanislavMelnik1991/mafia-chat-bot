"""Роль только для чтения: ``mafia_read``.

Сотрудник формулирует SQL SELECT, бот исполняет его под ``mafia_read`` и
присылает таблицу. Роль не может логиниться, не владеет объектами и не имеет
прав записи: INSERT/UPDATE/DELETE/DDL отклоняет сам Postgres, а не код
приложения. Дополнительно роль помечена ``default_transaction_read_only = on``.
Postgres применяет ролевые настройки при входе под ролью, а не при ``SET ROLE``
(проверено на 16.15), поэтому в пути бота запись запрещают именно гранты, а
read-only транзакцию выставляет сам API перед ``SET LOCAL ROLE``.

Роль — объект кластера, а миграции применяются к одной базе. Поэтому создание
роли идемпотентно: повторный ``upgrade`` в другой базе того же кластера не
падает на «role already exists», но заново выдаёт гранты в текущей базе и
заново фиксирует атрибуты роли. ``downgrade`` снимает привилегии только в
текущей базе; если роль успели выдать в другой базе кластера, ``DROP ROLE``
упадёт на зависимых привилегиях — тогда миграцию нужно откатить и там.

Revision ID: 0008_readonly
Revises: 0007_content_posts
Create Date: 2026-12-06 20:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008_readonly"
down_revision: str | None = "0007_content_posts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Создание роли идемпотентно (роль живёт в кластере, миграция — в базе).
# ALTER ROLE после этого приводит атрибуты к контракту, даже если роль уже была.
_CREATE_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mafia_read') THEN
        CREATE ROLE mafia_read NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
    END IF;
END
$$
"""

_ALTER_ROLE = """
ALTER ROLE mafia_read NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
"""

# Членство в mafia нужно приложению для SET LOCAL ROLE mafia_read.
_GRANT_MEMBERSHIP = "GRANT mafia_read TO mafia"

_GRANT_CONNECT = """
DO $$
BEGIN
    EXECUTE 'GRANT CONNECT ON DATABASE ' || quote_ident(current_database())
            || ' TO mafia_read';
END
$$
"""

_GRANT_SCHEMA_USAGE = "GRANT USAGE ON SCHEMA public TO mafia_read"

_GRANT_SELECT = "GRANT SELECT ON ALL TABLES IN SCHEMA public TO mafia_read"

# Будущие таблицы, созданные миграциями под mafia, читаются без правки грантов.
_GRANT_FUTURE_SELECT = """
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO mafia_read
"""

_SET_READ_ONLY = "ALTER ROLE mafia_read SET default_transaction_read_only = on"

_REVOKE_FUTURE_SELECT = """
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE SELECT ON TABLES FROM mafia_read
"""

_REVOKE_SELECT = "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM mafia_read"

_REVOKE_SCHEMA_USAGE = "REVOKE USAGE ON SCHEMA public FROM mafia_read"

_REVOKE_CONNECT = """
DO $$
BEGIN
    EXECUTE 'REVOKE CONNECT ON DATABASE ' || quote_ident(current_database())
            || ' FROM mafia_read';
END
$$
"""

_REVOKE_MEMBERSHIP = "REVOKE mafia_read FROM mafia"

# Без ревоков выше DROP ROLE упадёт на зависимых привилегиях.
_DROP_ROLE = "DROP ROLE IF EXISTS mafia_read"


def upgrade() -> None:
    for statement in (
        _CREATE_ROLE,
        _ALTER_ROLE,
        _GRANT_MEMBERSHIP,
        _GRANT_CONNECT,
        _GRANT_SCHEMA_USAGE,
        _GRANT_SELECT,
        _GRANT_FUTURE_SELECT,
        _SET_READ_ONLY,
    ):
        op.execute(statement)


def downgrade() -> None:
    for statement in (
        _REVOKE_FUTURE_SELECT,
        _REVOKE_SELECT,
        _REVOKE_SCHEMA_USAGE,
        _REVOKE_CONNECT,
        _REVOKE_MEMBERSHIP,
        _DROP_ROLE,
    ):
        op.execute(statement)
