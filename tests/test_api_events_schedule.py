"""GET /api/events (расписание), username цели и миграция 0004."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from tests.conftest import create_event, create_target, register, unique_tg_id


def _at(days: int, hours: int = 19) -> str:
    moment = datetime.now(UTC) + timedelta(days=days)
    return moment.replace(hour=hours, minute=0, second=0, microsecond=0).isoformat()


async def test_events_list_defaults_to_week_and_sorts_asc(client: httpx.AsyncClient) -> None:
    far = await create_event(client, starts_at=_at(20))
    late = await create_event(client, starts_at=_at(2))
    early = await create_event(client, starts_at=_at(1))

    response = await client.get("/api/events")
    assert response.status_code == 200, response.text
    items = response.json()["items"]

    ids = [item["id"] for item in items]
    assert far["id"] not in ids
    assert ids.index(early["id"]) < ids.index(late["id"])
    starts = [
        datetime.fromisoformat(item["starts_at"].replace("Z", "+00:00"))
        for item in items
    ]
    assert starts == sorted(starts)


async def test_events_list_date_filter(client: httpx.AsyncClient) -> None:
    event = await create_event(client, starts_at=_at(3))

    inside = await client.get(
        "/api/events", params={"from": _at(2), "to": _at(4)}
    )
    assert inside.status_code == 200
    assert event["id"] in [item["id"] for item in inside.json()["items"]]

    outside = await client.get(
        "/api/events", params={"from": _at(4), "to": _at(6)}
    )
    assert event["id"] not in [item["id"] for item in outside.json()["items"]]

    broken = await client.get("/api/events", params={"from": _at(5), "to": _at(1)})
    assert broken.status_code == 422


async def test_events_list_registered_flag_by_tg_id(
    client: httpx.AsyncClient,
) -> None:
    mine = await create_event(client, starts_at=_at(2))
    other = await create_event(client, starts_at=_at(3))
    tg_id = unique_tg_id()

    window = {"from": _at(1), "to": _at(4)}

    before = await client.get("/api/events", params={**window, "tg_id": tg_id})
    flags = {item["id"]: item["registered"] for item in before.json()["items"]}
    assert flags[mine["id"]] is False
    assert flags[other["id"]] is False

    reg = await register(
        client, mine["id"], player={"tg_id": tg_id, "nick": "Расписание"}, source="bot_dm"
    )
    assert reg.status_code == 201, reg.text

    after = await client.get("/api/events", params={**window, "tg_id": tg_id})
    flags = {item["id"]: item["registered"] for item in after.json()["items"]}
    assert flags[mine["id"]] is True
    assert flags[other["id"]] is False

    # Отменённая запись отметку снимает: registered читается только у активной.
    cancelled = await client.delete(
        f"/api/events/{mine['id']}/registrations/{reg.json()['id']}"
    )
    assert cancelled.status_code == 200
    again = await client.get("/api/events", params={**window, "tg_id": tg_id})
    flags = {item["id"]: item["registered"] for item in again.json()["items"]}
    assert flags[mine["id"]] is False


async def test_events_list_publications_with_username(
    client: httpx.AsyncClient,
) -> None:
    event = await create_event(client, starts_at=_at(3))
    target = await create_target(
        client, type="channel", title="pytest-канал", username="pytest_channel"
    )
    published = await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": target["id"]}
    )
    assert published.status_code == 202, published.text
    outbox_id = published.json()["outbox"][0]["id"]

    # Бот после отправки закрывает строку outbox с message_id — так он попадает
    # в publications, откуда расписание берёт ссылку.
    done = await client.post(
        f"/api/outbox/{outbox_id}/done", json={"message_id": 555}
    )
    assert done.status_code == 200

    response = await client.get(
        "/api/events", params={"from": _at(2), "to": _at(4), "status": "published"}
    )
    item = next(i for i in response.json()["items"] if i["id"] == event["id"])
    assert item["status"] == "published"
    assert item["publications"] == [
        {
            "target_id": target["id"],
            "kind": "players",
            "message_id": 555,
            "thread_id": None,
            "username": "pytest_channel",
        }
    ]


async def test_events_list_status_filter(client: httpx.AsyncClient) -> None:
    event = await create_event(client, starts_at=_at(3))
    window = {"from": _at(2), "to": _at(4)}
    draft = await client.get("/api/events", params={**window, "status": "published"})
    assert event["id"] not in [item["id"] for item in draft.json()["items"]]

    target = await create_target(client)
    await client.post(
        f"/api/events/{event['id']}/publish", json={"target_id": target["id"]}
    )
    published = await client.get("/api/events", params={**window, "status": "published"})
    assert event["id"] in [item["id"] for item in published.json()["items"]]


async def test_events_list_limit(client: httpx.AsyncClient) -> None:
    await create_event(client, starts_at=_at(1))
    await create_event(client, starts_at=_at(2))

    window = {"from": _at(1), "to": _at(4)}
    full = await client.get("/api/events", params=window)
    all_ids = [item["id"] for item in full.json()["items"]]
    assert len(all_ids) >= 2

    response = await client.get("/api/events", params={**window, "limit": 2})
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 2
    assert [item["id"] for item in items] == all_ids[:2]

    assert (await client.get("/api/events", params={"limit": 0})).status_code == 422


async def test_target_username_roundtrip(client: httpx.AsyncClient) -> None:
    created = await create_target(
        client, title="pytest-канал-юзернейм", username="@pytest_username"
    )
    assert created["username"] == "pytest_username"

    listed = await client.get("/api/targets")
    target = next(item for item in listed.json() if item["id"] == created["id"])
    assert target["username"] == "pytest_username"

    patched = await client.patch(
        f"/api/targets/{created['id']}", json={"username": "pytest_renamed"}
    )
    assert patched.status_code == 200
    assert patched.json()["username"] == "pytest_renamed"

    cleared = await client.patch(f"/api/targets/{created['id']}", json={"username": None})
    assert cleared.json()["username"] is None

    missing = await client.patch("/api/targets/999999999", json={"username": "pytest_x"})
    assert missing.status_code == 404


@pytest.mark.parametrize("username", ["", "  ", "@"])
async def test_target_username_blank_is_null(
    client: httpx.AsyncClient, username: str
) -> None:
    created = await create_target(client, title="pytest-канал-пусто", username=username)
    assert created["username"] is None


async def test_target_username_invalid(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/targets",
        json={
            "chat_id": -1000000000123,
            "type": "channel",
            "title": "pytest-канал-битый",
            "username": "не username",
        },
    )
    assert response.status_code == 422
