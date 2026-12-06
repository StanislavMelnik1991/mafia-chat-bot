"""Личка: /games, /schedule, /игры на фейковом API (respx)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.schedule import SCHEDULE_EMPTY, schedule_text
from bot.texts import API_UNAVAILABLE, GREETING
from tests.bot_helpers import (
    API_BASE,
    TG_BASE,
    api_client,
    feed,
    make_bot,
    make_dispatcher,
    message_update,
    sent_texts,
    settings,
    tg_message,
)

SCHEDULE_URL = f"{API_BASE}/api/events"


@pytest.fixture
async def env() -> Any:
    api = api_client()
    cfg = settings()
    bot = make_bot()
    dispatcher = make_dispatcher(api, cfg)
    yield SimpleNamespace(api=api, cfg=cfg, bot=bot, dp=dispatcher)
    await bot.session.close()
    await api.aclose()


def schedule_item(event_id: int = 1, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": event_id,
        "title": "Игровой день",
        "kind": "game_day",
        "format": "semisport",
        "starts_at": "2026-12-12T18:30:00+03:00",
        "ends_at": "2026-12-12T23:30:00+03:00",
        "venue": "Клуб на Тестовой",
        "host_name": "А, Б",
        "status": "published",
        "registered": False,
        "publications": [],
    }
    payload.update(overrides)
    return payload


def mock_telegram_send() -> respx.Route:
    return respx.post(f"{TG_BASE}/sendMessage").mock(return_value=tg_message())


def mock_schedule(items: list[dict[str, Any]]) -> respx.Route:
    return respx.get(url__startswith=f"{SCHEDULE_URL}?").mock(
        return_value=httpx.Response(200, json={"items": items})
    )


@respx.mock
async def test_games_sends_schedule_for_this_player(env: Any) -> None:
    items = [
        schedule_item(1, registered=True, publications=[
            {
                "target_id": 22,
                "kind": "players",
                "message_id": 8,
                "thread_id": None,
                "username": "drani4ak_test_chennel",
            }
        ]),
        schedule_item(2, starts_at="2026-12-13T12:00:00+03:00", ends_at=None),
    ]
    route = mock_schedule(items)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/games"))

    assert sent_texts(send) == [schedule_text(items, "Europe/Minsk")]
    params = route.calls[-1].request.url.params
    assert params["tg_id"] == "111"
    assert params["status"] == "published"
    # Потолок API — 100: «…и ещё N» в личке считается от настоящего числа.
    assert params["limit"] == "100"


@respx.mock
@pytest.mark.parametrize("command", ["/games", "/schedule", "/игры", "/Games"])
async def test_every_schedule_command_is_served(env: Any, command: str) -> None:
    mock_schedule([schedule_item()])
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update(command, update_id=len(command)))

    assert sent_texts(send)[-1].startswith("Ближайшая неделя:")
    assert "12.12, суббота 18:30-23:30 — Полуспорт, ведущие: А, Б" in sent_texts(send)[-1]


@respx.mock
async def test_games_empty_week(env: Any) -> None:
    mock_schedule([])
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/games"))

    assert sent_texts(send) == [SCHEDULE_EMPTY]


@respx.mock
async def test_games_api_failure_is_reported(env: Any) -> None:
    respx.get(url__startswith=f"{SCHEDULE_URL}?").mock(
        return_value=httpx.Response(500, json={"detail": "db down"})
    )
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/games"))

    assert sent_texts(send) == [API_UNAVAILABLE]


@respx.mock
async def test_games_does_not_answer_in_group_chat(env: Any) -> None:
    update = message_update("/games")
    update["message"]["chat"] = {"id": -100500, "type": "group"}
    mock_schedule([schedule_item()])
    send = mock_telegram_send()

    await feed(env.dp, env.bot, update)

    assert sent_texts(send)
    assert not sent_texts(send)[-1].startswith("Ближайшая неделя:")


@respx.mock
async def test_start_greeting_mentions_games(env: Any) -> None:
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/start"))

    assert sent_texts(send) == [GREETING]
    assert "Расписание — /games" in sent_texts(send)[-1]
