"""Учёт партий: роли, PUT результатов и признак scored в GET games.

Фикстура — две партии по 10 участников: восемь игроков, гость и аноним.
Баллы в первой партии выставлены (включая ноль и NULL), во второй — нет.
"""

import uuid
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from tests.conftest import (
    create_event,
    register,
    unique_nick,
    unique_tg_id,
)

SEED_SLUGS = {"mirnyi", "sherif", "don", "mafiya"}
ROLE_CYCLE = ("mirnyi", "sherif", "don", "mafiya")

# Баллы фикстуры: значения вводит админ, API их только хранит.
POINTS_WIN = [10, 9, 8, 7, 6, 5, 4, 3, 2, 0]
POINTS_SKILL = [
    Decimal("5.0"),
    Decimal("4.5"),
    Decimal("3.0"),
    Decimal("-1.5"),
    Decimal("0.0"),
    Decimal("-5.0"),
    Decimal("2.5"),
    Decimal("1.0"),
    Decimal("-0.5"),
    None,
]
PENALTIES = [Decimal("0.0"), None, Decimal("-1.0")] + [None] * 7


async def _participants(
    client: httpx.AsyncClient, event_id: int
) -> list[dict]:
    """10 регистраций: 8 игроков, гость и аноним (в порядке вставки)."""
    tg_ids: list[int] = []
    regs: list[dict] = []
    for _ in range(8):
        tg_id = unique_tg_id()
        tg_ids.append(tg_id)
        response = await register(
            client,
            event_id,
            player={"tg_id": tg_id, "nick": unique_nick()},
            source="admin",
        )
        assert response.status_code == 201, response.text
        regs.append(response.json())

    guest = await register(
        client,
        event_id,
        kind="guest",
        player={"name": "Гость"},
        guest_of_tg_id=tg_ids[0],
        source="guest",
    )
    assert guest.status_code == 201, guest.text
    regs.append(guest.json())

    anon = await register(client, event_id, kind="anonymous", source="anonymous")
    assert anon.status_code == 201, anon.text
    regs.append(anon.json())
    assert len(regs) == 10
    return regs


def _scored_payload(regs: list[dict]) -> list[dict]:
    payload = []
    for index, reg in enumerate(regs):
        item = {
            "registration_id": reg["id"],
            "role_slug": ROLE_CYCLE[index % len(ROLE_CYCLE)],
            "team_result": "win" if index % 2 == 0 else "lose",
            "points_win": POINTS_WIN[index],
            "points_skill": (
                None if POINTS_SKILL[index] is None else float(POINTS_SKILL[index])
            ),
        }
        if PENALTIES[index] is not None:
            item["penalty"] = float(PENALTIES[index])
        payload.append(item)
    return payload


def _unscored_payload(regs: list[dict]) -> list[dict]:
    """Роли и победа есть, баллов нет: партия нерейтинговая."""
    return [
        {
            "registration_id": reg["id"],
            "role_slug": ROLE_CYCLE[index % len(ROLE_CYCLE)],
            "team_result": "na",
        }
        for index, reg in enumerate(regs)
    ]


async def _two_games(
    client: httpx.AsyncClient,
) -> tuple[dict, list[dict], dict, dict]:
    event = await create_event(client)
    regs = await _participants(client, event["id"])

    first = await client.post(
        f"/api/events/{event['id']}/games", json={"seats_count": 10}
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        f"/api/events/{event['id']}/games", json={"seats_count": 10}
    )
    assert second.status_code == 201, second.text
    return event, regs, first.json(), second.json()


async def test_games_scored_flag_and_amounts(client: httpx.AsyncClient) -> None:
    event, regs, first, second = await _two_games(client)
    assert (first["seq"], second["seq"]) == (1, 2)
    assert first["status"] == "draft" and first["scored"] is False
    assert first["participants"] == []

    with_points = await client.put(
        f"/api/games/{first['id']}/results", json=_scored_payload(regs)
    )
    assert with_points.status_code == 200, with_points.text
    body = with_points.json()
    assert body["scored"] is True
    assert body["status"] == "played"
    assert len(body["participants"]) == 10

    without_points = await client.put(
        f"/api/games/{second['id']}/results", json=_unscored_payload(regs)
    )
    assert without_points.status_code == 200, without_points.text
    assert without_points.json()["scored"] is False
    assert len(without_points.json()["participants"]) == 10

    listed = await client.get(f"/api/events/{event['id']}/games")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [item["seq"] for item in items] == [1, 2]
    flags = {item["seq"]: item["scored"] for item in items}
    assert flags == {1: True, 2: False}

    # Суммы и средние по фикстуре — считаем здесь, а не на глаз.
    participants = items[0]["participants"]
    wins = [item["points_win"] for item in participants]
    assert wins == POINTS_WIN
    assert sum(wins) == 54
    assert Decimal(sum(wins)) / Decimal(len(wins)) == Decimal("5.4")

    skills = [
        None if item["points_skill"] is None else Decimal(str(item["points_skill"]))
        for item in participants
    ]
    assert skills == POINTS_SKILL
    scored_skills = [value for value in skills if value is not None]
    assert len(scored_skills) == 9  # у десятого навык не выставлен
    assert sum(scored_skills) == Decimal("9.0")
    assert sum(scored_skills) / Decimal(len(scored_skills)) == Decimal("1.0")

    assert sum(1 for item in participants if item["points_win"] is None) == 0
    assert sum(1 for item in items[1]["participants"] if item["points_win"] is None) == 10

    # Ноль — выставленный ноль, а не «не выставлено».
    zero = next(item for item in participants if item["points_win"] == 0)
    assert zero["points_win"] == 0


async def test_repeated_put_does_not_duplicate_rows(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    event, regs, first, _ = await _two_games(client)
    payload = _scored_payload(regs)

    for _ in range(3):
        response = await client.put(
            f"/api/games/{first['id']}/results", json=payload
        )
        assert response.status_code == 200, response.text

    count = await session.scalar(
        select(func.count())
        .select_from(models.GameParticipant)
        .where(models.GameParticipant.game_id == first["id"])
    )
    assert count == 10

    listed = await client.get(f"/api/events/{event['id']}/games")
    participants = listed.json()["items"][0]["participants"]
    assert [item["registration_id"] for item in participants] == [
        reg["id"] for reg in regs
    ]
    assert [item["points_win"] for item in participants] == POINTS_WIN

    # Пустой набор очищает результаты и возвращает партию в черновик.
    cleared = await client.put(f"/api/games/{first['id']}/results", json=[])
    assert cleared.status_code == 200
    assert cleared.json()["participants"] == []
    assert cleared.json()["status"] == "draft"
    assert cleared.json()["scored"] is False


async def test_anonymous_and_guest_are_marked(client: httpx.AsyncClient) -> None:
    event, regs, first, _ = await _two_games(client)
    payload = _scored_payload(regs)
    # Анонимность берётся из регистрации: клиент не может её переключить.
    for item, reg in zip(payload, regs, strict=True):
        item["is_anonymous"] = not reg["is_anonymous"]

    response = await client.put(f"/api/games/{first['id']}/results", json=payload)
    assert response.status_code == 200, response.text
    participants = response.json()["participants"]

    by_reg = {item["registration_id"]: item for item in participants}
    anon = by_reg[regs[9]["id"]]
    assert anon["is_anonymous"] is True
    assert anon["kind"] == "anonymous"
    assert anon["player_id"] is None

    guest = by_reg[regs[8]["id"]]
    assert guest["is_anonymous"] is False
    assert guest["kind"] == "guest"

    assert sum(1 for item in participants if item["is_anonymous"]) == 1

    anon_in_list = await client.get(f"/api/events/{event['id']}/games")
    listed = {
        item["registration_id"]: item
        for item in anon_in_list.json()["items"][0]["participants"]
    }
    assert listed[regs[9]["id"]]["is_anonymous"] is True


async def test_results_validation(client: httpx.AsyncClient) -> None:
    event, regs, first, _ = await _two_games(client)
    good = _scored_payload(regs)
    saved = await client.put(f"/api/games/{first['id']}/results", json=good)
    assert saved.status_code == 200

    other_event = await create_event(client)
    foreign = await register(
        client,
        other_event["id"],
        player={"tg_id": unique_tg_id(), "nick": unique_nick()},
        source="admin",
    )
    assert foreign.status_code == 201
    foreign_id = foreign.json()["id"]

    bad_payloads = [
        # Чужая регистрация: строка принадлежит другому событию.
        [{"registration_id": foreign_id, "role_slug": "mirnyi", "team_result": "win"}],
        # Неизвестная роль.
        [{"registration_id": regs[0]["id"], "role_slug": "no-such-role", "team_result": "win"}],
        # Выход за диапазон точек.
        [
            {
                "registration_id": regs[0]["id"],
                "role_slug": "mirnyi",
                "team_result": "win",
                "points_win": 11,
            }
        ],
        [
            {
                "registration_id": regs[0]["id"],
                "role_slug": "mirnyi",
                "team_result": "win",
                "points_skill": -5.5,
            }
        ],
        [
            {
                "registration_id": regs[0]["id"],
                "role_slug": "mirnyi",
                "team_result": "win",
                "penalty": 1,
            }
        ],
        # Повтор registration_id в одном наборе.
        [
            {"registration_id": regs[0]["id"], "role_slug": "mirnyi", "team_result": "win"},
            {"registration_id": regs[0]["id"], "role_slug": "don", "team_result": "lose"},
        ],
        # Неизвестная регистрация.
        [{"registration_id": 10**15, "role_slug": "mirnyi", "team_result": "win"}],
    ]
    for payload in bad_payloads:
        response = await client.put(
            f"/api/games/{first['id']}/results", json=payload
        )
        assert response.status_code == 422, (payload, response.text)

    # Проваленные попытки не испортили сохранённый набор.
    listed = await client.get(f"/api/events/{event['id']}/games")
    kept = listed.json()["items"][0]["participants"]
    assert [item["registration_id"] for item in kept] == [reg["id"] for reg in regs]
    assert [item["points_win"] for item in kept] == POINTS_WIN

    assert (await client.put("/api/games/999999999/results", json=[])).status_code == 404
    assert (
        await client.get("/api/events/999999999/games")
    ).status_code == 404

    # Номер партии уникален внутри события; автоматический seq продолжает ряд.
    duplicate = await client.post(
        f"/api/events/{event['id']}/games", json={"seq": 1, "seats_count": 8}
    )
    assert duplicate.status_code == 409
    explicit = await client.post(
        f"/api/events/{event['id']}/games", json={"seq": 5, "seats_count": 8}
    )
    assert explicit.status_code == 201, explicit.text
    assert explicit.json()["seq"] == 5
    auto = await client.post(
        f"/api/events/{event['id']}/games", json={"seats_count": 8}
    )
    assert auto.status_code == 201
    assert auto.json()["seq"] == 6


async def test_roles_seed_and_new_role_in_results(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    listed = await client.get("/api/roles")
    assert listed.status_code == 200, listed.text
    roles = {item["slug"]: item for item in listed.json()}
    assert SEED_SLUGS <= set(roles)
    assert [roles[slug]["title"] for slug in ("mirnyi", "sherif", "don", "mafiya")] == [
        "мирный",
        "шериф",
        "дон",
        "мафия",
    ]
    assert all(roles[slug]["is_active"] for slug in SEED_SLUGS)

    suffix = uuid.uuid4().hex[:8]
    created = await client.post(
        "/api/roles", json={"title": f"pytest-путана-{suffix}"}
    )
    assert created.status_code == 201, created.text
    role = created.json()
    assert role["slug"].isascii() and role["slug"].isalnum()
    assert "putana" in role["slug"]  # кириллица транслитерирована в slug
    assert role["title"] == f"pytest-путана-{suffix}"
    assert role["is_active"] is True

    again = await client.post("/api/roles", json={"slug": role["slug"]})
    assert again.status_code in (400, 422)  # title обязателен — 422 от схемы
    duplicate = await client.post(
        "/api/roles", json={"title": "Дубль", "slug": role["slug"]}
    )
    assert duplicate.status_code == 409

    empty = await client.post("/api/roles", json={"title": "   "})
    assert empty.status_code == 422

    # Новая роль сразу работает в результатах: роли расширяемы без миграции.
    event = await create_event(client)
    regs = await _participants(client, event["id"])
    game = await client.post(
        f"/api/events/{event['id']}/games", json={"seats_count": 10}
    )
    payload = _scored_payload(regs)
    payload[0]["role_slug"] = role["slug"]
    response = await client.put(
        f"/api/games/{game.json()['id']}/results", json=payload
    )
    assert response.status_code == 200, response.text
    first = response.json()["participants"][0]
    assert first["role_slug"] == role["slug"]
    assert first["role_title"] == f"pytest-путана-{suffix}"

    roles_after = await client.get("/api/roles")
    assert role["slug"] in {item["slug"] for item in roles_after.json()}


async def test_role_without_title_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/roles", json={"slug": "pytestslug"})
    assert response.status_code == 422


async def test_unknown_game_event_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/events/999999999/games")).status_code == 404
    assert (
        await client.post(
            "/api/events/999999999/games", json={"seats_count": 10}
        )
    ).status_code == 404


@pytest.mark.parametrize("seats", [0, -1, 101])
async def test_seats_count_validation(client: httpx.AsyncClient, seats: int) -> None:
    event = await create_event(client)
    response = await client.post(
        f"/api/events/{event['id']}/games", json={"seats_count": seats}
    )
    assert response.status_code == 422
