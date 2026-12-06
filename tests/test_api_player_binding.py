"""Связка tg_id ↔ ник: объект ``player`` в ответе регистрации.

Контракт: ответ POST /api/events/{id}/registrations дополняется
``player: {id, tg_id, nick, display, has_nick}``; has_nick — у игрока заполнены
nick_display и nick_slug. Один tg_id — одна строка players.
"""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from tests.conftest import create_event, register, unique_nick, unique_tg_id

# Поля ответа, которые были до карточки: их набор не должен меняться.
BASE_FIELDS = {
    "id",
    "event_id",
    "player_id",
    "kind",
    "is_anonymous",
    "display",
    "anon_seq",
    "status",
    "source",
    "seat_no",
    "table_no",
    "arrival_time",
    "created_at",
}


async def _players(session: AsyncSession, tg_id: int) -> list[models.Player]:
    rows = await session.execute(
        select(models.Player).where(models.Player.tg_id == tg_id)
    )
    return list(rows.scalars())


async def test_new_player_has_no_nick_then_nick_saved(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Новый игрок: has_nick=false, после ответа ник сохранён на той же строке."""
    event = await create_event(client)
    tg_id = unique_tg_id()

    first = await register(
        client, event["id"], player={"tg_id": tg_id}, kind="registered", source="bot_dm"
    )
    assert first.status_code == 201, first.text
    body = first.json()
    assert set(body) == BASE_FIELDS | {"player"}
    assert body["kind"] == "registered"
    assert body["player"]["tg_id"] == tg_id
    assert body["player"]["id"] == body["player_id"]
    assert body["player"]["nick"] is None
    assert body["player"]["has_nick"] is False
    assert body["display"] == f"Игрок {body['player_id']}"

    nick = unique_nick("Живой")
    second = await register(
        client,
        event["id"],
        player={"tg_id": tg_id, "nick": nick},
        kind="registered",
        source="bot_dm",
    )
    assert second.status_code == 200, second.text
    updated = second.json()
    assert updated["id"] == body["id"], "та же регистрация, не новая строка"
    assert updated["player"]["id"] == body["player"]["id"], "тот же игрок"
    assert updated["player"]["nick"] == nick
    assert updated["player"]["has_nick"] is True
    assert updated["display"] == nick
    assert len(await _players(session, tg_id)) == 1


async def test_second_event_same_tg_id_is_known_player(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Игрок с ником на другом событии: регистрация создана, has_nick=true."""
    first_event = await create_event(client)
    second_event = await create_event(client)
    tg_id = unique_tg_id()
    nick = unique_nick("Живой")

    first = await register(
        client,
        first_event["id"],
        player={"tg_id": tg_id, "nick": nick},
        kind="registered",
        source="bot_dm",
    )
    assert first.status_code == 201, first.text
    assert first.json()["player"]["has_nick"] is True

    second = await register(
        client, second_event["id"], player={"tg_id": tg_id}, kind="registered", source="bot_dm"
    )
    assert second.status_code == 201, "регистрация на втором событии создана"
    body = second.json()
    assert body["id"] != first.json()["id"]
    assert body["player"]["id"] == first.json()["player"]["id"]
    assert body["player"]["tg_id"] == tg_id
    assert body["player"]["nick"] == nick
    assert body["player"]["has_nick"] is True
    assert len(await _players(session, tg_id)) == 1


async def test_repeat_registration_is_not_created_again(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Повтор на том же событии: 200, та же регистрация, игрок один."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    nick = unique_nick("Живой")

    first = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": nick}, kind="registered"
    )
    assert first.status_code == 201

    again = await register(
        client, event["id"], player={"tg_id": tg_id}, kind="registered"
    )
    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert again.json()["player"]["has_nick"] is True
    assert len(await _players(session, tg_id)) == 1


async def test_existing_player_with_tg_id_and_empty_nick(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Строка players с tg_id и пустым ником: имеет has_nick=false."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    player = models.Player(tg_id=tg_id, kind="registered")
    session.add(player)
    await session.commit()
    await session.refresh(player)

    created = await register(
        client, event["id"], player={"tg_id": tg_id}, kind="registered", source="bot_dm"
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["player"]["id"] == player.id
    assert body["player"]["nick"] is None
    assert body["player"]["has_nick"] is False

    nick = unique_nick("Живой")
    saved = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": nick}, kind="registered"
    )
    assert saved.status_code == 200
    assert saved.json()["player"]["id"] == player.id
    assert saved.json()["player"]["has_nick"] is True
    assert len(await _players(session, tg_id)) == 1


async def test_nick_change_updates_single_player_row(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Смена ника обновляет строку players, а не создаёт вторую."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    first_nick = unique_nick("Первый")
    second_nick = unique_nick("Второй")

    first = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": first_nick}, kind="registered"
    )
    assert first.status_code == 201

    renamed = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": second_nick}, kind="registered"
    )
    assert renamed.status_code == 200
    assert renamed.json()["player"]["id"] == first.json()["player"]["id"]
    assert renamed.json()["player"]["nick"] == second_nick

    players = await _players(session, tg_id)
    assert len(players) == 1
    assert players[0].nick_display == second_nick


async def test_guest_has_no_tg_id_and_keeps_binding(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Гость не получает tg_id и не трогает связку хозяина."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    nick = unique_nick("Хозяин")

    host = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": nick}, kind="registered"
    )
    assert host.status_code == 201, host.text

    guest = await register(
        client,
        event["id"],
        player={"name": "Гость Хозяина"},
        kind="guest",
        guest_of_tg_id=tg_id,
    )
    assert guest.status_code == 201, guest.text
    body = guest.json()
    assert body["kind"] == "guest"
    assert body["player"]["id"] != host.json()["player"]["id"]
    assert body["player"]["tg_id"] is None
    # Имя гостя — не ник: slug не заполнен, has_nick=false.
    assert body["player"]["nick"] == "Гость Хозяина"
    assert body["player"]["has_nick"] is False
    assert len(await _players(session, tg_id)) == 1

    host_players = await _players(session, tg_id)
    assert host_players[0].nick_display == nick
    assert host_players[0].nick_slug is not None


async def test_anonymous_registration_has_no_player(client: httpx.AsyncClient) -> None:
    """Аноним — строка участия без игрока: player=null."""
    event = await create_event(client)
    response = await register(client, event["id"], player={}, kind="anonymous")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kind"] == "anonymous"
    assert body["player"] is None


async def test_participants_also_carry_player(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Список участников отдаёт тот же объект player (общая схема)."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    nick = unique_nick("Живой")
    created = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": nick}, kind="registered"
    )
    assert created.status_code == 201

    body = (await client.get(f"/api/events/{event['id']}/participants")).json()
    assert body["total"] == 1
    item: dict[str, Any] = body["items"][0]
    assert set(item) == BASE_FIELDS | {"player"}
    assert item["player"]["tg_id"] == tg_id
    assert item["player"]["nick"] == nick
    assert item["player"]["has_nick"] is True


async def test_has_nick_counts_only_canonical_pair(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """nick_display без slug — ник не канонизирован, has_nick=false."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    player = models.Player(tg_id=tg_id, kind="registered", nick_display="Полуник")
    session.add(player)
    await session.commit()

    response = await register(
        client, event["id"], player={"tg_id": tg_id}, kind="registered"
    )
    assert response.status_code == 201, response.text
    assert response.json()["player"]["nick"] == "Полуник"
    assert response.json()["player"]["has_nick"] is False
    count = await session.scalar(
        select(func.count()).select_from(models.Player).where(models.Player.tg_id == tg_id)
    )
    assert count == 1
