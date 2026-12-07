"""Личка: /stats и кнопки периодов на фейковом API (respx).

Текст ответа сверяется с макетом из карточки; порядок ролей — тот, что отдал
API (games DESC), поэтому в макете роли уже отсортированы.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.stats import (
    STATS_NO_GAMES,
    STATS_NO_PROFILE,
    stats_text,
)
from bot.texts import API_UNAVAILABLE
from tests.bot_helpers import (
    API_BASE,
    TG_BASE,
    api_client,
    callback_update,
    feed,
    form,
    make_bot,
    make_dispatcher,
    message_update,
    sent_texts,
    settings,
    tg_message,
    tg_ok,
)

STATS_URL = f"{API_BASE}/api/players/111/stats"

# Ответ API на 12 партий: 5 побед, 8 партий с баллами, средний доп. балл 1.8.
EXAMPLE: dict[str, Any] = {
    "tg_id": 111,
    "nick": "Тестовый Игрок",
    "from": "2026-11-06T12:00:00+00:00",
    "to": "2026-12-06T12:00:00+00:00",
    "games": 12,
    "wins": 5,
    "win_rate": 41.7,
    "by_role": [
        {"role_slug": "mirnyi", "title": "мирный", "games": 6, "wins": 2},
        {"role_slug": "mafiya", "title": "мафия", "games": 3, "wins": 1},
        {"role_slug": "sherif", "title": "шериф", "games": 2, "wins": 1},
        {"role_slug": "don", "title": "дон", "games": 1, "wins": 1},
    ],
    "rated_games": 8,
    "avg_skill_points": 1.8,
    "total_points": 14.5,
}
EXPECTED_30 = (
    "За 30 дней: 12 игр, 5 побед (42%).\n"
    "Роли: мирный 6 (2), мафия 3 (1), шериф 2 (1), дон 1 (1).\n"
    "С баллами: 8 игр, средний доп. балл 1.8.\n"
    "Всего баллов: 14.5."
)


@pytest.fixture
async def env() -> Any:
    api = api_client()
    cfg = settings()
    bot = make_bot()
    dispatcher = make_dispatcher(api, cfg)
    yield SimpleNamespace(api=api, cfg=cfg, bot=bot, dp=dispatcher)
    await bot.session.close()
    await api.aclose()


def mock_telegram_send() -> respx.Route:
    return respx.post(f"{TG_BASE}/sendMessage").mock(return_value=tg_message())


def mock_stats(payload: dict[str, Any], status: int = 200) -> respx.Route:
    return respx.get(url__startswith=STATS_URL).mock(
        return_value=httpx.Response(status, json=payload)
    )


def _params(route: respx.Route) -> dict[str, str]:
    return dict(route.calls[-1].request.url.params)


def _from_delta(route: respx.Route) -> float:
    """Насколько начало окна в запросе отличается от «сейчас минус N дней»."""
    raw = _params(route)["from"]
    start = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return (datetime.now(UTC) - start).total_seconds()


def _keyboard(send: respx.Route) -> list[list[dict[str, str]]]:
    markup = form(send.calls[-1]).get("reply_markup")
    assert markup, "у сообщения нет клавиатуры"
    return json.loads(markup)["inline_keyboard"]


@respx.mock
async def test_stats_default_shows_period_buttons(env: Any) -> None:
    route = mock_stats(EXAMPLE)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/stats"))

    assert sent_texts(send) == [EXPECTED_30]
    keyboard = _keyboard(send)
    assert [button["text"] for button in keyboard[0]] == ["7 дней", "30 дней", "Всё время"]
    assert [button["callback_data"] for button in keyboard[0]] == [
        "stats:7",
        "stats:30",
        "stats:all",
    ]
    # Экран, а не справка: под периодами всегда есть возврат в меню клуба.
    assert keyboard[1] == [{"text": "← Назад", "callback_data": "menu:main"}]
    # Без аргумента — окно 30 дней, конец окна API берёт сам (без to).
    assert 30 * 86400 - 120 < _from_delta(route) < 30 * 86400 + 120
    assert "to" not in _params(route)
    assert _params(route).get("tg_id") is None
    assert route.calls[-1].request.url.path == "/api/players/111/stats"


@respx.mock
async def test_stats_explicit_period_keeps_screen_buttons(env: Any) -> None:
    route = mock_stats(EXAMPLE)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/stats 30"))

    assert sent_texts(send) == [EXPECTED_30]
    keyboard = _keyboard(send)
    assert [button["callback_data"] for button in keyboard[0]] == [
        "stats:7",
        "stats:30",
        "stats:all",
    ]
    assert keyboard[1][0]["callback_data"] == "menu:main"
    assert 30 * 86400 - 120 < _from_delta(route) < 30 * 86400 + 120


@respx.mock
@pytest.mark.parametrize("command", ["/stats 7", "/stats 7д"])
async def test_stats_seven_days(env: Any, command: str) -> None:
    route = mock_stats(EXAMPLE)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update(command))

    assert sent_texts(send)[-1].startswith("За 7 дней: 12 игр, 5 побед (42%).")
    assert 7 * 86400 - 120 < _from_delta(route) < 7 * 86400 + 120
    assert _keyboard(send)[-1][0]["callback_data"] == "menu:main"


@respx.mock
@pytest.mark.parametrize("command", ["/stats всё", "/stats все", "/stats all"])
async def test_stats_all_time_has_no_from(env: Any, command: str) -> None:
    route = mock_stats(EXAMPLE)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update(command))

    assert sent_texts(send)[-1].startswith("За всё время: 12 игр, 5 побед (42%).")
    assert "from" not in _params(route)
    assert _keyboard(send)[0][0]["callback_data"] == "stats:7"


@respx.mock
async def test_stats_empty_period(env: Any) -> None:
    empty = {**EXAMPLE, "games": 0, "wins": 0, "win_rate": 0.0, "by_role": [],
             "rated_games": 0, "avg_skill_points": None, "total_points": 0.0}
    mock_stats(empty)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/stats 30"))

    assert sent_texts(send) == [STATS_NO_GAMES]
    keyboard = _keyboard(send)
    assert [button["callback_data"] for button in keyboard[0]] == [
        "stats:7",
        "stats:30",
        "stats:all",
    ]
    assert keyboard[-1][0]["callback_data"] == "menu:main"


@respx.mock
async def test_stats_unknown_profile(env: Any) -> None:
    mock_stats({"detail": "игрок с таким tg_id не найден"}, status=404)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/stats"))

    assert sent_texts(send) == [STATS_NO_PROFILE]
    # Кнопки периодов бессмысленны: профиля нет, остаётся только возврат.
    assert _keyboard(send) == [[{"text": "← Назад", "callback_data": "menu:main"}]]


@respx.mock
async def test_stats_api_failure_is_reported(env: Any) -> None:
    mock_stats({"detail": "db down"}, status=500)
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/stats 30"))

    assert sent_texts(send) == [API_UNAVAILABLE]


@respx.mock
async def test_stats_button_switches_period(env: Any) -> None:
    route = mock_stats(EXAMPLE)
    respx.post(f"{TG_BASE}/answerCallbackQuery").mock(return_value=tg_ok())
    edit = respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "message_id": 50,
                    "date": 1_700_000_000,
                    "chat": {"id": 111, "type": "private"},
                    "text": "ok",
                },
            },
        )
    )

    await feed(env.dp, env.bot, callback_update("stats:7"))

    assert sent_texts(edit)[-1].startswith("За 7 дней: 12 игр, 5 побед (42%).")
    assert 7 * 86400 - 120 < _from_delta(route) < 7 * 86400 + 120
    # Кнопки остаются: можно переключить период ещё раз.
    assert [button["text"] for button in _keyboard(edit)[0]] == [
        "7 дней",
        "30 дней",
        "Всё время",
    ]


@respx.mock
async def test_stats_uses_tg_id_from_message(env: Any) -> None:
    route = respx.get(url__startswith=f"{API_BASE}/api/players/").mock(
        return_value=httpx.Response(200, json=EXAMPLE)
    )
    mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/stats 30", user_id=777))

    assert route.calls[-1].request.url.path == "/api/players/777/stats"


def test_stats_text_is_within_telegram_limit() -> None:
    many_roles = [
        {"role_slug": f"role{i}", "title": f"роль {i}", "games": 1, "wins": 0}
        for i in range(500)
    ]
    text = stats_text({**EXAMPLE, "by_role": many_roles}, "30 дней")
    assert len(text) <= 4000
    assert text.endswith("…")


def test_stats_text_without_points_has_no_points_lines() -> None:
    payload = {
        "games": 2,
        "wins": 1,
        "win_rate": 50.0,
        "by_role": [{"role_slug": "mirnyi", "title": "мирный", "games": 2, "wins": 1}],
        "rated_games": 0,
        "avg_skill_points": None,
        "total_points": 0.0,
    }
    assert stats_text(payload, "7 дней") == (
        "За 7 дней: 2 игры, 1 победа (50%).\n"
        "Роли: мирный 2 (1)."
    )


def test_stats_text_without_average_but_with_points() -> None:
    payload = {
        "games": 3,
        "wins": 0,
        "win_rate": 0.0,
        "by_role": [{"role_slug": "don", "title": "дон", "games": 3, "wins": 0}],
        "rated_games": 3,
        "avg_skill_points": None,
        "total_points": 4.0,
    }
    assert stats_text(payload, "30 дней") == (
        "За 30 дней: 3 игры, 0 побед (0%).\n"
        "Роли: дон 3 (0).\n"
        "С баллами: 3 игры.\n"
        "Всего баллов: 4."
    )
