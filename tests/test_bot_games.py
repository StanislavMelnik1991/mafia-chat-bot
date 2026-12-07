"""Личка: /games, /schedule, /игры открывают экран расписания с играми-кнопками."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.schedule import SCHEDULE_EMPTY, SCHEDULE_TITLE
from bot.texts import API_UNAVAILABLE, GREETING
from tests.bot_helpers import (
    API_BASE,
    TG_BASE,
    api_client,
    feed,
    form,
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


def keyboard(route: respx.Route) -> list[list[dict[str, str]]]:
    markup = form(route.calls[-1]).get("reply_markup")
    assert markup, "у сообщения нет клавиатуры"
    return json.loads(markup)["inline_keyboard"]


@respx.mock
async def test_games_sends_schedule_buttons_for_this_player(env: Any) -> None:
    items = [
        schedule_item(1, registered=True),
        schedule_item(2, starts_at="2026-12-13T12:00:00+03:00", ends_at=None),
    ]
    route = mock_schedule(items)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/games"))

    assert sent_texts(send) == [SCHEDULE_TITLE]
    buttons = [button for row in keyboard(send) for button in row]
    assert [button["text"] for button in buttons] == [
        "✅ 12.12, сб · 18:30-23:30 · Полуспорт · Клуб на Тестовой",
        "13.12, вс · 12:00 · Полуспорт · Клуб на Тестовой",
        "← Назад",
    ]
    assert [button["callback_data"] for button in buttons] == [
        "game:1:s",
        "game:2:s",
        "menu:main",
    ]
    params = route.calls[-1].request.url.params
    assert params["tg_id"] == "111"
    assert params["status"] == "published"
    # Потолок API — 100: экран не обрезает неделю дефолтными 20 событиями.
    assert params["limit"] == "100"


@respx.mock
@pytest.mark.parametrize("command", ["/games", "/schedule", "/игры", "/Games"])
async def test_every_schedule_command_opens_schedule_screen(env: Any, command: str) -> None:
    mock_schedule([schedule_item()])
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update(command, update_id=len(command)))

    assert sent_texts(send) == [SCHEDULE_TITLE]
    assert keyboard(send)[0][0]["callback_data"] == "game:1:s"


@respx.mock
async def test_games_empty_week(env: Any) -> None:
    mock_schedule([])
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/games"))

    assert sent_texts(send) == [SCHEDULE_EMPTY]
    assert keyboard(send) == [[{"text": "← Назад", "callback_data": "menu:main"}]]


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
    assert SCHEDULE_TITLE not in sent_texts(send)[-1]


@respx.mock
async def test_start_greeting_has_menu_buttons_instead_of_commands(env: Any) -> None:
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/start"))

    assert sent_texts(send) == [GREETING]
    assert "/games" not in sent_texts(send)[-1]
    assert keyboard(send)[0][0]["callback_data"] == "menu:schedule"
