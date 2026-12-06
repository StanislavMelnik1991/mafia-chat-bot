"""Токены сотрудников: выпуск, отзыв и список без раскрытия секрета.

В БД лежит только SHA-256 токена, поэтому открытый токен существует ровно
один момент — его печатает ``create``. Права берутся из ``api_tokens.role``
(``owner``|``staff``), привязка к человеку — ``staff_id`` (необязательна).

Примеры::

    python -m app.tokens create --role staff --label "Ира" --tg-id 123456789
    python -m app.tokens list
    python -m app.tokens revoke --id 3
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.db import SessionLocal
from app.security import HUMAN_ROLES, hash_token

TOKEN_BYTES = 32
TOKEN_PREFIX = "mafia_"


def generate_token() -> str:
    """Новый случайный токен: префикс для поиска в логах, 256 бит энтропии."""
    return f"{TOKEN_PREFIX}{secrets.token_urlsafe(TOKEN_BYTES)}"


async def ensure_staff(
    session: AsyncSession, *, tg_id: int, name: str, role: str
) -> models.Staff:
    """Сотрудник по tg_id: создать или обновить имя/роль и снова активировать."""
    staff = await session.get(models.Staff, tg_id)
    if staff is None:
        staff = models.Staff(tg_id=tg_id, name=name.strip(), role=role, active=True)
        session.add(staff)
    else:
        staff.name = name.strip()
        staff.role = role
        staff.active = True
    await session.flush()
    return staff


async def issue_token(
    session: AsyncSession,
    *,
    role: str,
    label: str,
    staff_id: int | None = None,
) -> tuple[models.ApiToken, str]:
    """Создать токен и вернуть пару (строка в БД, открытый токен один раз)."""
    raw = generate_token()
    row = models.ApiToken(
        token_sha256=hash_token(raw),
        role=role,
        label=label.strip(),
        staff_id=staff_id,
    )
    session.add(row)
    await session.flush()
    return row, raw


async def revoke_token(session: AsyncSession, token_id: int) -> models.ApiToken | None:
    """Пометить токен отозванным; NULL, если такого id нет."""
    row = await session.get(models.ApiToken, token_id)
    if row is None:
        return None
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        await session.flush()
    return row


async def _list_tokens(session: AsyncSession) -> list[models.ApiToken]:
    stmt = select(models.ApiToken).order_by(models.ApiToken.id)
    return list((await session.execute(stmt)).scalars().all())


async def _cmd_create(args: argparse.Namespace) -> int:
    if args.role not in HUMAN_ROLES:
        print(f"роль должна быть одной из {HUMAN_ROLES}", file=sys.stderr)
        return 2
    label = args.label.strip()
    if not label:
        print("нужен непустой --label", file=sys.stderr)
        return 2
    async with SessionLocal() as session:
        staff_id = None
        if args.tg_id is not None:
            staff = await ensure_staff(
                session,
                tg_id=args.tg_id,
                name=args.name or label,
                role=args.role,
            )
            staff_id = staff.tg_id
        row, raw = await issue_token(
            session, role=args.role, label=label, staff_id=staff_id
        )
        await session.commit()
        print(raw)
        print(
            f"токен #{row.id} роль={row.role} label={row.label!r} "
            f"staff_id={row.staff_id}: показывается один раз, в БД только SHA-256",
            file=sys.stderr,
        )
    return 0


async def _cmd_list(_args: argparse.Namespace) -> int:
    async with SessionLocal() as session:
        rows = await _list_tokens(session)
    if not rows:
        print("токенов нет")
        return 0
    print(f"{'id':>4}  {'role':<6}  {'label':<24}  {'staff_id':>12}  создан")
    for row in rows:
        state = "отозван" if row.revoked_at is not None else "активен"
        staff = "-" if row.staff_id is None else str(row.staff_id)
        print(
            f"{row.id:>4}  {row.role:<6}  {row.label[:24]:<24}  {staff:>12}  "
            f"{row.created_at:%Y-%m-%d %H:%M} {state}"
        )
    return 0


async def _cmd_revoke(args: argparse.Namespace) -> int:
    async with SessionLocal() as session:
        row = await revoke_token(session, args.id)
        if row is None:
            print(f"токен #{args.id} не найден", file=sys.stderr)
            return 1
        await session.commit()
        print(f"токен #{row.id} ({row.label}) отозван", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.tokens",
        description="Токены сотрудников внутреннего API (секрет печатается один раз).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="выпустить токен")
    create.add_argument("--role", required=True, choices=list(HUMAN_ROLES))
    create.add_argument("--label", required=True, help="подпись, например «Ира»")
    create.add_argument("--tg-id", type=int, default=None, help="привязать к staff.tg_id")
    create.add_argument(
        "--name", default=None, help="имя сотрудника (по умолчанию = label)"
    )
    create.set_defaults(handler=_cmd_create)

    listing = sub.add_parser("list", help="список токенов без секретов")
    listing.set_defaults(handler=_cmd_list)

    revoke = sub.add_parser("revoke", help="отозвать токен по id")
    revoke.add_argument("--id", type=int, required=True)
    revoke.set_defaults(handler=_cmd_revoke)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return asyncio.run(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
