"""Статистика игрока: агрегация партий, роли, баллы и окно периода.

Фикстура первой проверки — 12 партий одного игрока: 5 побед, роли как в
примере карточки, баллы выставлены в 8 партиях (средний доп. балл 1.8). В
каждой партии есть ещё гость и аноним — они в статистику игрока не попадают.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from tests.conftest import create_event, register, unique_nick, unique_tg_id

# (роль, результат, баллы за победу, доп. балл, штраф) — 12 партий.
# 5 побед: мирный 2, шериф 1, дон 1, мафия 1.
FIXTURE: tuple[tuple[str, str, int | None, float | None, float | None], ...] = (
    ("mirnyi", "win", 10, 3.0, -1.0),
    ("mirnyi", "win", 9, 2.5, None),
    ("mirnyi", "lose", 8, 2.0, None),
    ("mirnyi", "lose", None, None, None),
    ("mirnyi", "lose", None, None, None),
    ("mirnyi", "lose", None, None, None),
    ("sherif", "win", 7, 1.5, -0.5),
    ("sherif", "lose", 6, 1.0, None),
    ("don", "win", 5, 0.5, None),
    ("mafiya", "win", 4, 0.0, None),
    ("mafiya", "lose", None, None, None),
    ("mafiya", "lose", 3, 3.9, None),
)

# Ожидания заданы здесь, а не считаются на глаз: сумма баллов за победу 52,
# сумма доп. баллов 14.4 (8 партий, среднее 1.8), штрафы -1.5 → всего 64.9.
EXPECTED_TOTAL_POINTS = 64.9


async def _add_participants(
    client: httpx.AsyncClient, event_id: int, tg_id: int, nick: str
) -> tuple[int, int, int]:
    """Регистрации одной партии: игрок, его гость и аноним."""
    player = await register(
        client, event_id, player={"tg_id": tg_id, "nick": nick}, source="admin"
    )
    assert player.status_code == 201, player.text
    guest = await register(
        client,
        event_id,
        kind="guest",
        player={"name": "Гость"},
        guest_of_tg_id=tg_id,
        source="guest",
    )
    assert guest.status_code == 201, guest.text
    anon = await register(client, event_id, kind="anonymous", source="anonymous")
    assert anon.status_code == 201, anon.text
    return player.json()["id"], guest.json()["id"], anon.json()["id"]


async def _play(
    client: httpx.AsyncClient, event_id: int, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Создать партию и записать её результаты."""
    game = await client.post(
        f"/api/events/{event_id}/games", json={"seats_count": 10}
    )
    assert game.status_code == 201, game.text
    results = await client.put(
        f"/api/games/{game.json()['id']}/results", json=rows
    )
    assert results.status_code == 200, results.text
    return results.json()


def _row(reg_id: int, role: str, result: str, win, skill, penalty) -> dict[str, Any]:
    item: dict[str, Any] = {
        "registration_id": reg_id,
        "role_slug": role,
        "team_result": result,
    }
    if win is not None:
        item["points_win"] = win
    if skill is not None:
        item["points_skill"] = skill
    if penalty is not None:
        item["penalty"] = penalty
    return item


async def _twelve_games(
    client: httpx.AsyncClient,
) -> tuple[int, str, int]:
    """12 партий фикстуры; возвращает (tg_id, ник, id события)."""
    tg_id = unique_tg_id()
    nick = unique_nick()
    event = await create_event(client)
    player_id, guest_id, anon_id = await _add_participants(
        client, event["id"], tg_id, nick
    )
    for role, result, win, skill, penalty in FIXTURE:
        await _play(
            client,
            event["id"],
            [
                _row(player_id, role, result, win, skill, penalty),
                # Гость и аноним в партии есть, но баллов у них нет и в
                # статистику игрока они попадать не должны.
                _row(guest_id, "mirnyi", "na", None, None, None),
                _row(anon_id, "mirnyi", "na", None, None, None),
            ],
        )
    return tg_id, nick, event["id"]


async def test_stats_aggregates_twelve_games(client: httpx.AsyncClient) -> None:
    tg_id, nick, event_id = await _twelve_games(client)

    response = await client.get(f"/api/players/{tg_id}/stats")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["tg_id"] == tg_id
    assert body["nick"] == nick
    assert body["from"] is None  # без from — всё время
    assert body["to"] is not None
    assert body["games"] == 12
    assert body["wins"] == 5
    assert body["win_rate"] == 41.7  # 5 из 12 — доля в процентах
    assert body["rated_games"] == 8
    assert body["avg_skill_points"] == 1.8
    assert body["total_points"] == EXPECTED_TOTAL_POINTS

    # Роли: сортировка games DESC, числа — из фикстуры.
    assert body["by_role"] == [
        {"role_slug": "mirnyi", "title": "мирный", "games": 6, "wins": 2},
        {"role_slug": "mafiya", "title": "мафия", "games": 3, "wins": 1},
        {"role_slug": "sherif", "title": "шериф", "games": 2, "wins": 1},
        {"role_slug": "don", "title": "дон", "games": 1, "wins": 1},
    ]

    # Сумма по ролям совпадает с итогом — гости и анонимы не задвоили счёт.
    assert sum(item["games"] for item in body["by_role"]) == body["games"]
    assert sum(item["wins"] for item in body["by_role"]) == body["wins"]

    # В партиях фикстуры реально три участника, включая гостя и анонима.
    games = await client.get(f"/api/events/{event_id}/games")
    assert games.status_code == 200
    participants = games.json()["items"][0]["participants"]
    assert len(participants) == 3
    assert sum(1 for item in participants if item["kind"] == "guest") == 1
    assert sum(1 for item in participants if item["kind"] == "anonymous") == 1


async def test_unrated_games_stay_out_of_rated_and_average(
    client: httpx.AsyncClient,
) -> None:
    """Партии без баллов не входят в rated_games и в средний доп. балл."""
    tg_id = unique_tg_id()
    event = await create_event(client)
    player_id, _guest_id, _anon_id = await _add_participants(
        client, event["id"], tg_id, unique_nick()
    )

    # Партия 1: баллы и доп. балл выставлены.
    await _play(client, event["id"], [_row(player_id, "mirnyi", "win", 5, 2.0, None)])
    # Партия 2: баллы есть, доп. балл — нет (в среднее не идёт).
    await _play(client, event["id"], [_row(player_id, "sherif", "lose", 0, None, None)])
    # Партия 3: баллов не выставляли вовсе.
    await _play(client, event["id"], [_row(player_id, "don", "na", None, None, None)])

    response = await client.get(f"/api/players/{tg_id}/stats")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["games"] == 3
    assert body["wins"] == 1
    assert body["rated_games"] == 2  # партия 3 без points_win не считается
    assert body["avg_skill_points"] == 2.0  # NULL-навык в среднее не попал
    assert body["total_points"] == 7.0  # 5 + 2.0, партия без баллов — ничего
    # У всех ролей по одной партии — порядок задаёт title (сортировка games DESC).
    assert [item["role_slug"] for item in body["by_role"]] == [
        "don",
        "mirnyi",
        "sherif",
    ]


async def test_player_without_games_returns_zeroes(client: httpx.AsyncClient) -> None:
    tg_id = unique_tg_id()
    event = await create_event(client)
    response = await register(
        client,
        event["id"],
        player={"tg_id": tg_id, "nick": unique_nick()},
        source="admin",
    )
    assert response.status_code == 201, response.text

    body = (await client.get(f"/api/players/{tg_id}/stats")).json()
    assert body["games"] == 0
    assert body["wins"] == 0
    assert body["win_rate"] == 0.0
    assert body["by_role"] == []
    assert body["rated_games"] == 0
    assert body["avg_skill_points"] is None
    assert body["total_points"] == 0.0


async def test_stats_counts_only_own_games(client: httpx.AsyncClient) -> None:
    """Двое в одной партии: каждый видит только свои игры и свой ник."""
    event = await create_event(client)
    first_tg, second_tg = unique_tg_id(), unique_tg_id()
    first_nick, second_nick = unique_nick(), unique_nick()
    first = await register(
        client, event["id"], player={"tg_id": first_tg, "nick": first_nick}, source="admin"
    )
    second = await register(
        client, event["id"], player={"tg_id": second_tg, "nick": second_nick}, source="admin"
    )
    assert first.status_code == second.status_code == 201

    await _play(
        client,
        event["id"],
        [
            _row(first.json()["id"], "mirnyi", "win", 10, 1.0, None),
            _row(second.json()["id"], "mafiya", "lose", 2, 0.5, None),
        ],
    )

    first_body = (await client.get(f"/api/players/{first_tg}/stats")).json()
    second_body = (await client.get(f"/api/players/{second_tg}/stats")).json()
    assert (first_body["games"], first_body["wins"]) == (1, 1)
    assert (second_body["games"], second_body["wins"]) == (1, 0)
    assert first_body["nick"] == first_nick
    assert second_body["nick"] == second_nick
    assert second_nick not in str(first_body)


async def test_period_window_filters_games(client: httpx.AsyncClient) -> None:
    tg_id, _nick, _event_id = await _twelve_games(client)
    now = datetime.now(UTC)
    url = f"/api/players/{tg_id}/stats"

    inside = await client.get(
        url,
        params={
            "from": (now - timedelta(hours=1)).isoformat(),
            "to": (now + timedelta(hours=1)).isoformat(),
        },
    )
    assert inside.status_code == 200, inside.text
    assert inside.json()["games"] == 12
    assert inside.json()["from"] is not None

    # Окно в прошлом и окно в будущем партий не видят.
    past = await client.get(
        url,
        params={
            "from": (now - timedelta(days=2)).isoformat(),
            "to": (now - timedelta(days=1)).isoformat(),
        },
    )
    assert past.status_code == 200, past.text
    assert past.json()["games"] == 0
    assert past.json()["avg_skill_points"] is None

    future = await client.get(
        url,
        params={
            "from": (now + timedelta(days=1)).isoformat(),
            "to": (now + timedelta(days=2)).isoformat(),
        },
    )
    assert future.status_code == 200, future.text
    assert future.json()["games"] == 0

    # Без from окно начинается «со всего времени»: те же 12 партий.
    only_to = await client.get(url, params={"to": (now + timedelta(hours=1)).isoformat()})
    assert only_to.json()["from"] is None
    assert only_to.json()["games"] == 12

    bad = await client.get(
        url,
        params={
            "from": now.isoformat(),
            "to": (now - timedelta(days=1)).isoformat(),
        },
    )
    assert bad.status_code == 422


async def test_unknown_player_is_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/players/987654321987/stats")
    assert response.status_code == 404


async def test_stats_requires_admin_token(client: httpx.AsyncClient) -> None:
    tg_id = unique_tg_id()
    event = await create_event(client)
    await register(
        client, event["id"], player={"tg_id": tg_id, "nick": unique_nick()}, source="admin"
    )
    response = await client.get(
        f"/api/players/{tg_id}/stats", headers={"X-Admin-Token": "wrong"}
    )
    assert response.status_code == 401


@pytest.mark.parametrize("bad_tg", ["abc", "1.5"])
async def test_bad_tg_id_is_422(client: httpx.AsyncClient, bad_tg: str) -> None:
    assert (await client.get(f"/api/players/{bad_tg}/stats")).status_code == 422


async def test_stats_does_not_leak_service_ids(client: httpx.AsyncClient) -> None:
    """В ответе только оговорённые поля — ни id партий, ни id регистраций."""
    tg_id, _nick, _event_id = await _twelve_games(client)
    body = (await client.get(f"/api/players/{tg_id}/stats")).json()
    assert set(body) == {
        "tg_id",
        "nick",
        "from",
        "to",
        "games",
        "wins",
        "win_rate",
        "by_role",
        "rated_games",
        "avg_skill_points",
        "total_points",
    }
