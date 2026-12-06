"""Роль ``mafia_read``: чтение всех таблиц и отказ на запись на уровне прав БД.

Тесты идут в живую базу и проверяют ровно то, что увидит бот, исполнив SQL
сотрудника под ``SET LOCAL ROLE mafia_read``: SELECT проходит, INSERT/UPDATE/
DELETE/DDL отклоняет Postgres, а не приложение. Все изменения тестов
откатываются транзакцией — после прогона в базе ничего не остаётся.
"""

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

READONLY_ROLE = "mafia_read"


def _driver_error(exc: DBAPIError) -> asyncpg.exceptions.PostgresError:
    """Достаёт ошибку asyncpg из обёртки SQLAlchemy (orig — адаптер DBAPI)."""
    cause = exc.orig.__cause__ if exc.orig is not None else None
    assert isinstance(cause, asyncpg.exceptions.PostgresError), exc
    return cause


async def test_readonly_role_is_not_a_login_role(session: AsyncSession) -> None:
    """Роль не логинится и не является суперпользователем или владельцем объектов."""
    row = (
        await session.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication "
                "FROM pg_roles WHERE rolname = :name"
            ),
            {"name": READONLY_ROLE},
        )
    ).one()
    assert tuple(row) == (False, False, False, False, False)


async def test_readonly_role_reads_club_tables(session: AsyncSession) -> None:
    await session.execute(text(f"SET LOCAL ROLE {READONLY_ROLE}"))
    staff_rows = await session.scalar(text("SELECT count(*) FROM staff"))
    event_rows = await session.scalar(text("SELECT count(*) FROM events"))
    assert isinstance(staff_rows, int) and staff_rows >= 0
    assert isinstance(event_rows, int) and event_rows >= 0
    await session.rollback()


async def test_readonly_role_cannot_insert(session: AsyncSession) -> None:
    await session.execute(text(f"SET LOCAL ROLE {READONLY_ROLE}"))
    with pytest.raises(DBAPIError) as exc:
        await session.execute(
            text("INSERT INTO targets (chat_id, type, title) VALUES (1, 'channel', 'x')")
        )
    error = _driver_error(exc.value)
    assert isinstance(error, asyncpg.exceptions.InsufficientPrivilegeError)
    assert error.sqlstate == "42501"
    assert "permission denied for table targets" in str(error)
    await session.rollback()


async def test_readonly_role_cannot_update_or_delete(session: AsyncSession) -> None:
    await session.execute(text(f"SET LOCAL ROLE {READONLY_ROLE}"))
    with pytest.raises(DBAPIError) as exc:
        await session.execute(text("UPDATE targets SET title = title WHERE false"))
    assert isinstance(_driver_error(exc.value), asyncpg.exceptions.InsufficientPrivilegeError)
    await session.rollback()

    await session.execute(text(f"SET LOCAL ROLE {READONLY_ROLE}"))
    with pytest.raises(DBAPIError) as exc:
        await session.execute(text("DELETE FROM targets WHERE false"))
    assert isinstance(_driver_error(exc.value), asyncpg.exceptions.InsufficientPrivilegeError)
    await session.rollback()


async def test_readonly_role_cannot_create_tables(session: AsyncSession) -> None:
    await session.execute(text(f"SET LOCAL ROLE {READONLY_ROLE}"))
    with pytest.raises(DBAPIError) as exc:
        await session.execute(text("CREATE TABLE zz_pytest_readonly_probe (id int)"))
    error = _driver_error(exc.value)
    assert isinstance(error, asyncpg.exceptions.InsufficientPrivilegeError)
    assert "permission denied for schema public" in str(error)
    await session.rollback()


async def test_default_privileges_cover_new_tables(session: AsyncSession) -> None:
    """Таблица, созданная под mafia после миграции, читается без новых грантов."""
    await session.execute(text("CREATE TABLE zz_pytest_read_probe (id int)"))
    await session.execute(text(f"SET LOCAL ROLE {READONLY_ROLE}"))
    assert await session.scalar(text("SELECT count(*) FROM zz_pytest_read_probe")) == 0
    await session.rollback()
    assert await session.scalar(text("SELECT to_regclass('public.zz_pytest_read_probe')")) is None
