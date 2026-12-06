"""Тесты обработчиков лички: deep-link, запись, время прибытия, гость, отмена."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.texts import (
    ASK_GUEST,
    ASK_GUEST_TIME,
    ASK_MORE_GUESTS,
    ASK_NAME,
    ASK_TIME,
    BAD_TIME,
    CANCEL_DONE,
    GREETING,
    GUEST_EMPTY,
    SKIP_DONE,
    TIME_SAVED,
)
from tests.bot_helpers import (
    API_BASE,
    TG_BASE,
    api_client,
    callback_update,
    event_json,
    feed,
    form,
    json_body,
    make_bot,
    make_dispatcher,
    message_update,
    registration_json,
    sent_texts,
    settings,
    tg_message,
    tg_ok,
)

EVENT = f"{API_BASE}/api/events/7"
REGISTRATIONS = f"{EVENT}/registrations"
REGISTRATION = f"{REGISTRATIONS}/42"
GUEST_REGISTRATION = f"{REGISTRATIONS}/43"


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


def mock_callback_answer() -> respx.Route:
    return respx.post(f"{TG_BASE}/answerCallbackQuery").mock(return_value=tg_ok())


def mock_event() -> respx.Route:
    return respx.get(EVENT).mock(return_value=httpx.Response(200, json=event_json()))


@respx.mock
async def test_start_without_payload_greets(env: Any) -> None:
    send = mock_telegram_send()
    await feed(env.dp, env.bot, message_update("/start"))
    assert sent_texts(send) == [GREETING]


@respx.mock
async def test_start_deep_link_shows_event_and_join_button(env: Any) -> None:
    mock_event()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/start e_7"))

    text = sent_texts(send)[-1]
    assert text.splitlines() == ["07.12, понедельник", "19:00", "Спорт", "Ведущий: Ведущий"]
    markup = json.loads(form(send.calls[-1])["reply_markup"])
    assert markup["inline_keyboard"][0][0]["callback_data"] == "join:7"
    assert markup["inline_keyboard"][0][0]["text"] == "Записаться"


@respx.mock
async def test_start_deep_link_unknown_event(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/99").mock(
        return_value=httpx.Response(404, json={"detail": "событие 99 не найдено"})
    )
    send = mock_telegram_send()
    await feed(env.dp, env.bot, message_update("/start e_99"))
    assert "Не нашёл такое событие" in sent_texts(send)[-1]


@respx.mock
async def test_join_known_player_is_idempotent(env: Any) -> None:
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(200, json=registration_json(41, "Волк"))
    )
    respx.get(f"{EVENT}/participants").mock(
        return_value=httpx.Response(
            200,
            json={"total": 3, "items": [{"id": 39}, {"id": 40}, {"id": 41}]},
        )
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))

    body = json_body(post.calls[-1])
    assert body["player"]["tg_id"] == 111
    assert body["kind"] == "registered"
    assert sent_texts(send)[-1] == "Вы уже записаны, место 3."


@respx.mock
async def test_join_new_player_asks_name_then_time_then_guest(env: Any) -> None:
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Иван Петров")),
        ]
    )
    patch = respx.patch(REGISTRATION).mock(
        return_value=httpx.Response(
            200, json=registration_json(42, "Иван Петров", arrival_time="19:30")
        )
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    assert sent_texts(send)[-1] == ASK_NAME

    await feed(env.dp, env.bot, message_update("Иван Петров"))
    body = json_body(post.calls[-1])
    assert body["player"] == {"tg_id": 111, "name": "Иван Петров"}
    assert post.call_count == 2
    assert sent_texts(send)[-1] == f"Записал: Иван Петров.\n{ASK_TIME}"

    await feed(env.dp, env.bot, message_update("19:30"))
    assert json_body(patch.calls[-1]) == {"arrival_time": "19:30"}
    assert sent_texts(send)[-1] == f"{TIME_SAVED.format(time='19:30')}\n{ASK_GUEST}"

    await feed(env.dp, env.bot, message_update("/skip"))
    assert sent_texts(send)[-1] == SKIP_DONE


@respx.mock
async def test_bad_time_reprompts_and_skip_is_optional(env: Any) -> None:
    mock_event()
    respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Волк")),
        ]
    )
    patch = respx.patch(REGISTRATION).mock(
        return_value=httpx.Response(200, json=registration_json(42, "Волк"))
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Волк"))
    await feed(env.dp, env.bot, message_update("вечером"))
    assert sent_texts(send)[-1] == BAD_TIME
    assert not patch.called

    await feed(env.dp, env.bot, message_update("/skip"))
    assert sent_texts(send)[-1] == ASK_GUEST
    assert not patch.called


@respx.mock
async def test_single_word_answer_saved_as_nick(env: Any) -> None:
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Волк")),
        ]
    )
    mock_callback_answer()
    mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Волк"))

    assert json_body(post.calls[-1])["player"] == {"tg_id": 111, "nick": "Волк"}


@respx.mock
async def test_guest_registered_with_host_tg_id_and_time(env: Any) -> None:
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
            httpx.Response(201, json=registration_json(43, "Гость Петя", kind="guest")),
        ]
    )
    respx.patch(REGISTRATION).mock(
        return_value=httpx.Response(
            200, json=registration_json(42, "Игрок", arrival_time="19:00")
        )
    )
    patch_guest = respx.patch(GUEST_REGISTRATION).mock(
        return_value=httpx.Response(
            200,
            json=registration_json(43, "Гость Петя", kind="guest", arrival_time="19:45"),
        )
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Игрок"))
    await feed(env.dp, env.bot, message_update("19:00"))
    await feed(env.dp, env.bot, message_update("Гость Петя"))

    guest_body = json_body(post.calls[-1])
    assert guest_body["kind"] == "guest"
    assert guest_body["guest_of_tg_id"] == 111
    assert guest_body["player"] == {"name": "Гость Петя"}
    assert sent_texts(send)[-1] == f"Записал гостя: Гость Петя.\n{ASK_GUEST_TIME}"

    await feed(env.dp, env.bot, message_update("19:45"))
    assert json_body(patch_guest.calls[-1]) == {"arrival_time": "19:45"}
    assert sent_texts(send)[-1] == f"{TIME_SAVED.format(time='19:45')}\n{ASK_MORE_GUESTS}"

    await feed(env.dp, env.bot, message_update("/skip"))
    assert sent_texts(send)[-1] == SKIP_DONE


@respx.mock
async def test_guest_without_name_not_created(env: Any) -> None:
    mock_event()
    respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
        ]
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Игрок"))
    await feed(env.dp, env.bot, message_update("/skip"))
    await feed(env.dp, env.bot, message_update("   "))

    assert sent_texts(send)[-1] == GUEST_EMPTY


@respx.mock
async def test_skip_closes_dialog_after_guest_question(env: Any) -> None:
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
        ]
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Игрок"))
    await feed(env.dp, env.bot, message_update("/skip"))
    assert sent_texts(send)[-1] == ASK_GUEST

    await feed(env.dp, env.bot, message_update("/skip"))
    assert sent_texts(send)[-1] == SKIP_DONE
    calls_before = post.call_count
    await feed(env.dp, env.bot, message_update("Петя"))
    assert post.call_count == calls_before  # состояние очищено, гость не создаётся
    assert "Не понял" in sent_texts(send)[-1]


@respx.mock
async def test_cancel_deletes_registration(env: Any) -> None:
    mock_event()
    respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
        ]
    )
    delete = respx.delete(REGISTRATION).mock(
        return_value=httpx.Response(200, json=registration_json(42, "Игрок", status="cancelled"))
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Игрок"))
    await feed(env.dp, env.bot, message_update("/cancel"))

    assert delete.called
    assert sent_texts(send)[-1] == CANCEL_DONE


@respx.mock
async def test_cannot_come_text_cancels(env: Any) -> None:
    mock_event()
    respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
        ]
    )
    delete = respx.delete(REGISTRATION).mock(
        return_value=httpx.Response(200, json=registration_json(42, "Игрок", status="cancelled"))
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Игрок"))
    await feed(env.dp, env.bot, message_update("Не смогу"))

    assert delete.called
    assert sent_texts(send)[-1] == CANCEL_DONE
