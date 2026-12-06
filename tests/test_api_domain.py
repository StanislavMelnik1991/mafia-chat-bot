"""Внутренний API: события, публикации, регистрации, участники, outbox."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.main import app
from tests.conftest import create_event, create_target, register, unique_tg_id


async def _count(session: AsyncSession, model: type, *where: object) -> int:
    stmt = select(func.count()).select_from(model)
    for condition in where:
        stmt = stmt.where(condition)
    return int(await session.scalar(stmt) or 0)


async def _outbox_rows(
    session: AsyncSession, event_id: int, kind: str | None = None
) -> list[models.Outbox]:
    stmt = select(models.Outbox).where(models.Outbox.event_id == event_id)
    if kind is not None:
        stmt = stmt.where(models.Outbox.kind == kind)
    return list((await session.execute(stmt)).scalars())


# --------------------------------------------------------------------------- #
# События
# --------------------------------------------------------------------------- #


async def test_create_event_and_get_details(client: httpx.AsyncClient) -> None:
    event = await create_event(client)
    assert event["status"] == "draft"
    assert event["id"] > 0

    response = await client.get(f"/api/events/{event['id']}")
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == event["title"]
    assert body["publications"] == []


async def test_create_event_validation(client: httpx.AsyncClient) -> None:
    base = {
        "title": "pytest-валидация",
        "kind": "game_day",
        "format": "city",
        "starts_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    }

    past = await client.post(
        "/api/events",
        json={**base, "starts_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat()},
    )
    assert past.status_code == 422

    zero_capacity = await client.post("/api/events", json={**base, "capacity": 0})
    assert zero_capacity.status_code == 422

    negative_capacity = await client.post("/api/events", json={**base, "capacity": -3})
    assert negative_capacity.status_code == 422


async def test_unknown_event_returns_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/events/999999999")
    assert response.status_code == 404
    reg = await register(client, 999999999, player={"tg_id": unique_tg_id(), "nick": "Никто"})
    assert reg.status_code == 404


async def test_admin_token_is_required() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/api/outbox/pending")).status_code == 401
        assert (await client.get("/api/targets")).status_code == 401
        wrong = await client.get(
            "/api/outbox/pending", headers={"X-Admin-Token": "definitely-wrong"}
        )
        assert wrong.status_code == 401


# --------------------------------------------------------------------------- #
# Публикации и outbox
# --------------------------------------------------------------------------- #


async def test_publish_creates_two_posts_and_is_idempotent(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    event = await create_event(client)
    target = await create_target(client)

    response = await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": target["id"]}
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "published"
    assert sorted(pub["kind"] for pub in body["publications"]) == ["announce", "players"]
    assert sorted(row["kind"] for row in body["outbox"]) == ["announce", "players"]

    announce = next(row for row in body["outbox"] if row["kind"] == "announce")
    assert event["title"] in announce["payload"]["text"]
    assert announce["chat_id"] == target["chat_id"]

    again = await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": target["id"]}
    )
    assert again.status_code == 202
    publications = await _count(
        session, models.Publication, models.Publication.event_id == event["id"]
    )
    outbox = await _count(session, models.Outbox, models.Outbox.event_id == event["id"])
    assert publications == 2
    assert outbox == 2
    detail = (await client.get(f"/api/events/{event['id']}")).json()
    assert detail["status"] == "published"
    assert len(detail["publications"]) == 2


async def test_publish_unknown_target(client: httpx.AsyncClient) -> None:
    event = await create_event(client)
    response = await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": 999999999}
    )
    assert response.status_code == 404


async def test_outbox_pending_done_and_fail(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    event = await create_event(client)
    target = await create_target(client)
    await client.post(f"/api/events/{event['id']}/publish", json={"target_id": target["id"]})

    pending = await client.get("/api/outbox/pending", params={"limit": 50})
    assert pending.status_code == 200
    rows = [row for row in pending.json() if row["event_id"] == event["id"]]
    assert sorted(row["kind"] for row in rows) == ["announce", "players"]

    announce = next(row for row in rows if row["kind"] == "announce")
    players = next(row for row in rows if row["kind"] == "players")

    done = await client.post(f"/api/outbox/{announce['id']}/done", json={"message_id": 555})
    assert done.status_code == 200
    assert done.json()["status"] == "sent"
    assert done.json()["attempts"] == 1

    publications = (
        await session.execute(
            select(models.Publication)
            .where(
                models.Publication.event_id == event["id"],
                models.Publication.kind == "announce",
            )
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    assert publications[0].message_id == 555

    failed = await client.post(
        f"/api/outbox/{players['id']}/fail", json={"error": "Bad Request: chat not found"}
    )
    assert failed.status_code == 200
    body = failed.json()
    assert body["status"] == "failed"
    assert body["last_error"] == "Bad Request: chat not found"

    left = await client.get("/api/outbox/pending", params={"limit": 50})
    assert [row for row in left.json() if row["event_id"] == event["id"]] == []


# --------------------------------------------------------------------------- #
# Регистрации и участники
# --------------------------------------------------------------------------- #


async def test_registration_is_idempotent(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    event = await create_event(client)
    tg_id = unique_tg_id()
    payload = {"player": {"tg_id": tg_id, "nick": "Вася"}, "kind": "registered"}

    first = await register(client, event["id"], **payload)
    assert first.status_code == 201, first.text
    second = await register(client, event["id"], **payload)
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]

    assert (
        await _count(
            session, models.Registration, models.Registration.event_id == event["id"]
        )
        == 1
    )
    participants = (await client.get(f"/api/events/{event['id']}/participants")).json()
    assert participants["total"] == 1
    assert participants["items"][0]["display"] == "Вася"


async def test_telegram_name_hint_does_not_rename_existing_player(
    client: httpx.AsyncClient,
) -> None:
    """Повторный вход в бота присылает name из Telegram — он не должен менять ник."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    first = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": "Волк"}, kind="registered"
    )
    assert first.status_code == 201, first.text

    again = await register(
        client, event["id"], player={"tg_id": tg_id, "name": "Иван Петров"}, kind="registered"
    )
    assert again.status_code == 200, again.text

    participants = (await client.get(f"/api/events/{event['id']}/participants")).json()
    assert [item["display"] for item in participants["items"]] == ["Волк"]


async def test_explicit_nick_updates_display_after_name_hint(
    client: httpx.AsyncClient,
) -> None:
    """Сначала name из Telegram, затем явный ник: в посте должен быть ник."""
    event = await create_event(client)
    tg_id = unique_tg_id()
    hint = await register(
        client, event["id"], player={"tg_id": tg_id, "name": "Иван Петров"}, kind="registered"
    )
    assert hint.status_code == 201, hint.text
    assert hint.json()["display"] == "Иван Петров"

    named = await register(
        client, event["id"], player={"tg_id": tg_id, "nick": "Драничак"}, kind="registered"
    )
    assert named.status_code == 200, named.text

    participants = (await client.get(f"/api/events/{event['id']}/participants")).json()
    assert [item["display"] for item in participants["items"]] == ["Драничак"]


async def test_players_outbox_attempts_reset_on_new_registration(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Счётчик попыток не должен накапливать успешные правки (иначе пост замирает)."""
    event = await create_event(client)
    target = await create_target(client)
    await client.post(f"/api/events/{event['id']}/publish", json={"target_id": target["id"]})

    rows = await _outbox_rows(session, event["id"], "players")
    assert len(rows) == 1
    row = rows[0]
    row.status = "sent"
    row.attempts = 3
    await session.commit()

    response = await register(
        client,
        event["id"],
        player={"tg_id": unique_tg_id(), "nick": "Новый"},
        kind="registered",
    )
    assert response.status_code == 201, response.text

    await session.refresh(row)
    assert row.status == "pending"
    assert row.attempts == 0


async def test_nick_slug_uniqueness_via_api(client: httpx.AsyncClient) -> None:
    event = await create_event(client)
    first = await register(
        client,
        event["id"],
        player={"tg_id": unique_tg_id(), "nick": "Драничак"},
        kind="registered",
    )
    assert first.status_code == 201, first.text

    collision = await register(
        client,
        event["id"],
        player={"tg_id": unique_tg_id(), "nick": "Drani4ak"},
        kind="registered",
    )
    assert collision.status_code == 409
    assert "ник" in collision.json()["detail"]


async def test_same_tg_id_is_same_player_across_events(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    first_event = await create_event(client)
    second_event = await create_event(client)
    tg_id = unique_tg_id()

    a = await register(
        client, first_event["id"], player={"tg_id": tg_id, "nick": "Ира"}, kind="registered"
    )
    b = await register(
        client, second_event["id"], player={"tg_id": tg_id, "nick": "Ира"}, kind="registered"
    )
    assert a.status_code == 201
    assert b.status_code == 201
    assert a.json()["player_id"] == b.json()["player_id"]


async def test_anonymous_numbering(client: httpx.AsyncClient) -> None:
    event = await create_event(client)
    created = []
    for _ in range(3):
        response = await register(client, event["id"], player={}, kind="anonymous")
        assert response.status_code == 201, response.text
        created.append(response.json())

    assert [reg["display"] for reg in created] == ["Аноним 1", "Аноним 2", "Аноним 3"]
    assert [reg["anon_seq"] for reg in created] == [1, 2, 3]
    assert all(reg["player_id"] is None for reg in created)
    assert all(reg["kind"] == "anonymous" for reg in created)

    cancelled = await client.delete(
        f"/api/events/{event['id']}/registrations/{created[1]['id']}"
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    fourth = await register(client, event["id"], player={}, kind="anonymous")
    assert fourth.status_code == 201
    assert fourth.json()["display"] == "Аноним 4"


async def test_participants_order_and_total(client: httpx.AsyncClient) -> None:
    event = await create_event(client)
    tg_first = unique_tg_id()
    tg_second = unique_tg_id()

    await register(
        client, event["id"], player={"tg_id": tg_first, "nick": "Первый"}, kind="registered"
    )
    await register(
        client, event["id"], player={"tg_id": tg_second, "nick": "Второй"}, kind="registered"
    )
    await register(
        client,
        event["id"],
        player={"name": "Гость Первого"},
        kind="guest",
        guest_of_tg_id=tg_first,
    )
    await register(client, event["id"], player={}, kind="anonymous")

    body = (await client.get(f"/api/events/{event['id']}/participants")).json()
    assert body["total"] == 4
    kinds = [item["kind"] for item in body["items"]]
    assert kinds == ["registered", "registered", "guest", "anonymous"]
    assert [item["display"] for item in body["items"]] == [
        "Первый",
        "Второй",
        "Гость Первого",
        "Аноним 1",
    ]


async def test_guest_is_linked_to_host_player(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    event = await create_event(client)
    host_tg = unique_tg_id()
    host = await register(
        client, event["id"], player={"tg_id": host_tg, "nick": "Хозяин"}, kind="registered"
    )
    guest = await register(
        client,
        event["id"],
        player={},
        kind="guest",
        guest_of_tg_id=host_tg,
    )
    assert guest.status_code == 201, guest.text
    assert guest.json()["kind"] == "guest"
    assert guest.json()["display"] == "Гость Хозяин"

    second = await register(
        client, event["id"], player={}, kind="guest", guest_of_tg_id=host_tg
    )
    assert second.json()["display"] == "Гость Хозяин 2"

    guest_player = (
        await session.execute(
            select(models.Player)
            .where(models.Player.id == guest.json()["player_id"])
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert guest_player.kind == "guest"
    assert guest_player.tg_id is None
    assert guest_player.nick_slug is None
    assert guest_player.guest_of_player_id == host.json()["player_id"]


async def test_guest_of_unknown_host_rejected(client: httpx.AsyncClient) -> None:
    event = await create_event(client)
    response = await register(
        client, event["id"], player={}, kind="guest", guest_of_tg_id=unique_tg_id()
    )
    assert response.status_code == 422


async def test_cancel_registration_keeps_row(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    event = await create_event(client)
    created = await register(
        client,
        event["id"],
        player={"tg_id": unique_tg_id(), "nick": "Отменяемый"},
        kind="registered",
    )
    reg_id = created.json()["id"]

    response = await client.delete(f"/api/events/{event['id']}/registrations/{reg_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"

    participants = (await client.get(f"/api/events/{event['id']}/participants")).json()
    assert participants["total"] == 0
    assert participants["items"] == []
    assert (
        await _count(session, models.Registration, models.Registration.id == reg_id) == 1
    )

    missing = await client.delete(f"/api/events/{event['id']}/registrations/999999999")
    assert missing.status_code == 404


# --------------------------------------------------------------------------- #
# Дебаунс поста «участники»
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("registrations", [5])
async def test_outbox_debounce_five_registrations_one_pending(
    client: httpx.AsyncClient, session: AsyncSession, registrations: int
) -> None:
    event = await create_event(client)
    target = await create_target(client)
    await client.post(f"/api/events/{event['id']}/publish", json={"target_id": target["id"]})

    for i in range(registrations):
        response = await register(
            client,
            event["id"],
            player={"tg_id": unique_tg_id(), "nick": f"Игрок{i}"},
            kind="registered",
        )
        assert response.status_code == 201, response.text

    rows = await _outbox_rows(session, event["id"], "players")
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "pending"
    assert f"участники ({registrations})" in row.payload["text"]

    now = datetime.now(UTC)
    assert row.available_at > now + timedelta(seconds=1)
    assert row.available_at <= now + timedelta(seconds=10)

    pending = await client.get("/api/outbox/pending", params={"limit": 100})
    ids = [item["id"] for item in pending.json()]
    assert row.id not in ids, "дебаунс: строка players ещё не должна быть доступна"
