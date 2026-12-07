"""Личка клуба: кнопочные экраны меню, расписание-кнопки, карточка игры.

Сверяются тексты и подписи кнопок ровно по формату карточки, переходы между
экранами (включая «← Назад» по origin), DELETE при отмене записи и лимиты
Telegram на callback_data.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.menu import (
    BACK_TEXT,
    game_screen,
    main_screen,
    regs_screen,
    schedule_screen,
    stats_keyboard,
)
from bot.schedule import REGS_EMPTY, SCHEDULE_EMPTY
from bot.texts import GREETING, event_card_text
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
    registration_json,
    sent_texts,
    settings,
    tg_message,
    tg_ok,
)

EVENTS_URL = f"{API_BASE}/api/events"
EVENT_7 = f"{API_BASE}/api/events/7"
REGISTRATIONS_7 = f"{EVENT_7}/registrations"
REGISTRATION_42 = f"{REGISTRATIONS_7}/42"
STATS_URL = f"{API_BASE}/api/players/111/stats"
TZ = "Europe/Minsk"
BACK = {"text": BACK_TEXT, "callback_data": "menu:main"}


@pytest.fixture
async def env() -> Any:
    api = api_client()
    cfg = settings()
    bot = make_bot()
    dispatcher = make_dispatcher(api, cfg)
    yield SimpleNamespace(api=api, cfg=cfg, bot=bot, dp=dispatcher)
    await bot.session.close()
    await api.aclose()


def mock_send() -> respx.Route:
    return respx.post(f"{TG_BASE}/sendMessage").mock(return_value=tg_message())


def mock_edit() -> respx.Route:
    return respx.post(f"{TG_BASE}/editMessageText").mock(return_value=tg_message(50))


def mock_ack() -> respx.Route:
    return respx.post(f"{TG_BASE}/answerCallbackQuery").mock(return_value=tg_ok())


def mock_events(items: list[dict[str, Any]]) -> respx.Route:
    return respx.get(url__startswith=f"{EVENTS_URL}?").mock(
        return_value=httpx.Response(200, json={"items": items})
    )


def mock_event(**overrides: Any) -> respx.Route:
    return respx.get(EVENT_7).mock(
        return_value=httpx.Response(200, json=event_payload(**overrides))
    )


def event_payload(event_id: int = 7, **overrides: Any) -> dict[str, Any]:
    """Событие недели: 12.12.2026 — суббота, 18:30, полуспорт, «Аранская, зал 2»."""
    payload: dict[str, Any] = {
        "id": event_id,
        "title": "Игровой день",
        "kind": "game_day",
        "format": "semisport",
        "starts_at": "2026-12-12T18:30:00+03:00",
        "ends_at": None,
        "venue": "Аранская, зал 2",
        "host_name": "Ведущий",
        "status": "published",
        "registered": False,
        "publications": [],
    }
    payload.update(overrides)
    return payload


def keyboard(route: respx.Route) -> list[list[dict[str, str]]]:
    markup = form(route.calls[-1]).get("reply_markup")
    assert markup, "у сообщения нет клавиатуры"
    return json.loads(markup)["inline_keyboard"]


def labels(rows: list[list[dict[str, str]]]) -> list[str]:
    return [button["text"] for row in rows for button in row]


def datas(rows: list[list[dict[str, str]]]) -> list[str]:
    return [button["callback_data"] for row in rows for button in row]


@respx.mock
async def test_start_opens_main_menu_with_three_buttons(env: Any) -> None:
    send = mock_send()

    await feed(env.dp, env.bot, message_update("/start"))

    assert sent_texts(send) == [GREETING]
    rows = keyboard(send)
    assert labels(rows) == ["Расписание", "Мои записи", "Статистика"]
    assert datas(rows) == ["menu:schedule", "menu:regs", "menu:stats"]


def test_greeting_does_not_mention_commands() -> None:
    for command in ("/games", "/schedule", "/stats", "/cancel"):
        assert command not in GREETING


@respx.mock
async def test_schedule_screen_shows_game_buttons_and_back(env: Any) -> None:
    items = [
        event_payload(7, registered=True, venue="Аранская, зал 2"),
        event_payload(
            8,
            format="sport",
            starts_at="2026-12-13T12:00:00+03:00",
            ends_at="2026-12-13T16:00:00+03:00",
            venue=None,
        ),
    ]
    events = mock_events(items)
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("menu:schedule"))

    assert sent_texts(edit) == ["Ближайшие игры:"]
    rows = keyboard(edit)
    assert labels(rows) == [
        "✅ 12.12, сб · 18:30 · Полуспорт · Аранская",
        "13.12, вс · 12:00-16:00 · Спорт",
        BACK_TEXT,
    ]
    assert datas(rows) == ["game:7:s", "game:8:s", "menu:main"]
    params = events.calls[-1].request.url.params
    assert params["tg_id"] == "111"
    assert params["status"] == "published"


@respx.mock
async def test_schedule_screen_without_games_has_back_only(env: Any) -> None:
    mock_events([])
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("menu:schedule"))

    assert sent_texts(edit) == [SCHEDULE_EMPTY]
    assert keyboard(edit) == [[BACK]]


@respx.mock
async def test_game_card_of_registered_player_offers_cancel(env: Any) -> None:
    mock_event(registered=True)
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("game:7:s"))

    assert sent_texts(edit) == [event_card_text(event_payload(registered=True), TZ, "Вы записаны.")]
    rows = keyboard(edit)
    assert rows[0] == [{"text": "Отменить запись", "callback_data": "cancel:7:s"}]
    assert rows[1] == [{"text": BACK_TEXT, "callback_data": "menu:schedule"}]


@respx.mock
async def test_game_card_of_free_player_offers_join(env: Any) -> None:
    mock_event(registered=False)
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("game:7:r"))

    assert sent_texts(edit)[-1].endswith("Запись открыта.")
    rows = keyboard(edit)
    assert rows[0] == [{"text": "Записаться", "callback_data": "join:7"}]
    assert rows[-1] == [{"text": BACK_TEXT, "callback_data": "menu:regs"}]


@respx.mock
async def test_game_card_of_closed_event_has_only_back(env: Any) -> None:
    mock_event(status="cancelled")
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("game:7:s"))

    assert sent_texts(edit)[-1].endswith("Запись закрыта.")
    assert datas(keyboard(edit)) == ["menu:schedule"]


@respx.mock
async def test_regs_screen_shows_only_registered_games(env: Any) -> None:
    items = [
        event_payload(7, registered=True),
        event_payload(8, starts_at="2026-12-13T12:00:00+03:00", ends_at=None),
    ]
    mock_events(items)
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("menu:regs"))

    assert sent_texts(edit) == ["Мои записи:"]
    rows = keyboard(edit)
    assert labels(rows) == ["✅ 12.12, сб · 18:30 · Полуспорт · Аранская", BACK_TEXT]
    assert datas(rows) == ["game:7:r", "menu:main"]


@respx.mock
async def test_regs_screen_without_registrations(env: Any) -> None:
    mock_events([event_payload(7)])
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("menu:regs"))

    assert sent_texts(edit) == [REGS_EMPTY]
    assert keyboard(edit) == [[BACK]]


@respx.mock
async def test_cancel_button_deletes_registration_and_redraws_card(env: Any) -> None:
    mock_event(registered=True)
    respx.post(REGISTRATIONS_7).mock(
        return_value=httpx.Response(200, json=registration_json(42, "Волк"))
    )
    delete = respx.delete(REGISTRATION_42).mock(
        return_value=httpx.Response(
            200, json=registration_json(42, "Волк", status="cancelled")
        )
    )
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("cancel:7:s"))

    assert delete.called
    assert delete.calls[-1].request.method == "DELETE"
    text = sent_texts(edit)[-1]
    assert "Запись отменена." in text
    assert text.endswith("Запись отменена.")
    rows = keyboard(edit)
    assert rows[0] == [{"text": "Записаться", "callback_data": "join:7"}]
    assert rows[1] == [{"text": BACK_TEXT, "callback_data": "menu:schedule"}]


@respx.mock
async def test_cancel_button_without_active_registration_says_nothing_to_cancel(
    env: Any,
) -> None:
    mock_event()
    respx.post(REGISTRATIONS_7).mock(
        return_value=httpx.Response(201, json=registration_json(43, "Игрок"))
    )
    delete = respx.delete(f"{REGISTRATIONS_7}/43").mock(
        return_value=httpx.Response(200, json=registration_json(43, "Игрок"))
    )
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("cancel:7:s"))

    assert delete.called, "пробную запись нужно снять, чтобы игрок не остался записан"
    assert "Активной записи не нашлось — отменять нечего." in sent_texts(edit)[-1]
    assert datas(keyboard(edit)) == ["join:7", "menu:schedule"]


@respx.mock
async def test_back_from_card_returns_to_schedule(env: Any) -> None:
    mock_event(registered=True)
    mock_events([event_payload(7, registered=True)])
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("game:7:s"))
    assert sent_texts(edit)[-1].endswith("Вы записаны.")

    await feed(env.dp, env.bot, callback_update("menu:schedule", update_id=3))

    assert sent_texts(edit)[-1] == "Ближайшие игры:"
    assert datas(keyboard(edit)) == ["game:7:s", "menu:main"]


@respx.mock
async def test_start_deep_link_opens_card_with_back_to_main(env: Any) -> None:
    mock_event()
    send = mock_send()

    await feed(env.dp, env.bot, message_update("/start e_7"))

    assert sent_texts(send)[-1].endswith("Запись открыта.")
    rows = keyboard(send)
    assert rows[0] == [{"text": "Записаться", "callback_data": "join:7"}]
    assert rows[1] == [{"text": BACK_TEXT, "callback_data": "menu:main"}]


@respx.mock
async def test_stats_screen_has_periods_and_back(env: Any) -> None:
    respx.get(url__startswith=STATS_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "tg_id": 111,
                "games": 2,
                "wins": 1,
                "win_rate": 50.0,
                "by_role": [],
                "rated_games": 0,
                "avg_skill_points": None,
                "total_points": 0.0,
            },
        )
    )
    edit = mock_edit()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("menu:stats"))

    assert sent_texts(edit)[0].startswith("За 30 дней: 2 игры, 1 победа (50%).")
    rows = keyboard(edit)
    assert datas(rows) == ["stats:7", "stats:30", "stats:all", "menu:main"]
    assert labels(rows)[-1] == BACK_TEXT


@respx.mock
async def test_edit_failure_sends_same_screen_as_new_message(env: Any) -> None:
    mock_events([])
    respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message can't be edited",
            },
        )
    )
    send = mock_send()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("menu:schedule"))

    assert sent_texts(send) == [SCHEDULE_EMPTY]
    assert keyboard(send) == [[BACK]]


@respx.mock
async def test_message_is_not_modified_is_swallowed(env: Any) -> None:
    mock_events([])
    respx.post(f"{TG_BASE}/editMessageText").mock(
        return_value=httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": (
                    "Bad Request: message is not modified: specified new message "
                    "content and reply markup are exactly the same"
                ),
            },
        )
    )
    send = mock_send()
    mock_ack()

    await feed(env.dp, env.bot, callback_update("menu:schedule"))

    assert not send.called, "«message is not modified» не должно слать дубль"


def test_all_callback_data_and_button_texts_fit_telegram_limits() -> None:
    items = [
        event_payload(7, registered=True),
        event_payload(
            9_999_999_999,
            registered=False,
            venue="Очень длинное название площадки, корпус 2",
            starts_at=None,
        ),
    ]
    screens = [
        main_screen(),
        schedule_screen(items, TZ),
        regs_screen(items, TZ),
        game_screen(items[0], TZ, "s"),
        game_screen(items[1], TZ, "r", registered=True),
        (GREETING, stats_keyboard(None)),
    ]
    for _text, markup in screens:
        for row in markup.inline_keyboard:
            for button in row:
                assert len(button.callback_data.encode("utf-8")) <= 64
                assert len(button.text) <= 64


def test_game_screen_for_event_without_date_says_date_unknown() -> None:
    event = event_payload(starts_at=None, venue=None)
    _text, markup = schedule_screen([event], TZ)

    assert markup.inline_keyboard[0][0].text == "Дата уточняется · Полуспорт"
