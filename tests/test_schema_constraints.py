"""Ограничения схемы в БД: уникальность tg_id/nick_slug и инварианты анонима."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from tests.conftest import unique_tg_id, unique_title


def _slug() -> str:
    return f"pytest{uuid.uuid4().hex[:10]}"


async def _event(session: AsyncSession) -> models.Event:
    event = models.Event(
        title=unique_title(),
        kind="game_day",
        format="sport",
        starts_at=datetime.now(UTC) + timedelta(days=2),
    )
    session.add(event)
    await session.commit()
    return event


async def _player(session: AsyncSession, tg_id: int | None = None) -> models.Player:
    player = models.Player(tg_id=tg_id or unique_tg_id(), kind="registered", nick_slug=_slug())
    session.add(player)
    await session.commit()
    return player


async def test_tg_id_is_unique(session: AsyncSession) -> None:
    tg_id = unique_tg_id()
    session.add(models.Player(tg_id=tg_id, kind="registered", nick_slug=_slug()))
    await session.commit()

    session.add(models.Player(tg_id=tg_id, kind="registered", nick_slug=_slug()))
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "uq_players_tg_id" in str(exc.value)
    await session.rollback()


async def test_nick_slug_is_unique(session: AsyncSession) -> None:
    slug = _slug()
    session.add(models.Player(tg_id=unique_tg_id(), kind="registered", nick_slug=slug))
    await session.commit()

    session.add(models.Player(tg_id=unique_tg_id(), kind="registered", nick_slug=slug))
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "uq_players_nick_slug" in str(exc.value)
    await session.rollback()


async def test_sequence_sql_increments_ids(session: AsyncSession) -> None:
    """id — BIGSERIAL: у вставленных строк id растут."""
    event = await _event(session)
    other = await _event(session)
    assert other.id > event.id > 0


async def test_anonymous_requires_null_player(session: AsyncSession) -> None:
    event = await _event(session)
    player = await _player(session)

    session.add(
        models.Registration(
            event_id=event.id,
            player_id=player.id,
            is_anonymous=True,
            anon_seq=1,
            display_snapshot="Аноним 1",
            source="anonymous",
        )
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "ck_registrations_anonymous_player" in str(exc.value)
    await session.rollback()


async def test_named_registration_requires_player(session: AsyncSession) -> None:
    event = await _event(session)

    session.add(
        models.Registration(
            event_id=event.id,
            player_id=None,
            is_anonymous=False,
            source="admin",
        )
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "ck_registrations" in str(exc.value)
    await session.rollback()


async def test_anonymous_label_must_match_sequence(session: AsyncSession) -> None:
    event = await _event(session)

    session.add(
        models.Registration(
            event_id=event.id,
            player_id=None,
            is_anonymous=True,
            anon_seq=2,
            display_snapshot="Аноним 3",
            source="anonymous",
        )
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "ck_registrations_anon_label" in str(exc.value)
    await session.rollback()


async def test_anonymous_without_sequence_rejected(session: AsyncSession) -> None:
    event = await _event(session)

    session.add(
        models.Registration(
            event_id=event.id,
            player_id=None,
            is_anonymous=True,
            anon_seq=None,
            display_snapshot="Аноним 1",
            source="anonymous",
        )
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "ck_registrations" in str(exc.value)
    await session.rollback()


async def test_anonymous_sequence_unique_per_event(session: AsyncSession) -> None:
    event = await _event(session)
    session.add(
        models.Registration(
            event_id=event.id,
            is_anonymous=True,
            anon_seq=1,
            display_snapshot="Аноним 1",
            source="anonymous",
        )
    )
    await session.commit()

    session.add(
        models.Registration(
            event_id=event.id,
            is_anonymous=True,
            anon_seq=1,
            display_snapshot="Аноним 1",
            source="anonymous",
        )
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "uq_registrations_event_anon_seq" in str(exc.value)
    await session.rollback()


async def test_registration_unique_per_event_and_player(session: AsyncSession) -> None:
    event = await _event(session)
    player = await _player(session)
    session.add(
        models.Registration(event_id=event.id, player_id=player.id, source="admin")
    )
    await session.commit()

    session.add(
        models.Registration(event_id=event.id, player_id=player.id, source="admin")
    )
    with pytest.raises(IntegrityError) as exc:
        await session.commit()
    assert "uq_registrations_event_player" in str(exc.value)
    await session.rollback()
