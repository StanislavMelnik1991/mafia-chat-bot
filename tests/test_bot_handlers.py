"""Тесты обработчиков лички: deep-link, запись, гость, отмена (respx)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.texts import (
    ASK_NAME,
    CANCEL_DONE,
    GREETING,
    GUEST_EMPTY,
    SKIP_DONE,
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

REGISTRATIONS = f"{API_BASE}/api/events/7/registrations"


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


@respx.mock
async def test_start_without_payload_greets(env: Any) -> None:
    send = mock_telegram_send()
    await feed(env.dp, env.bot, message_update("/start"))
    assert sent_texts(send) == [GREETING]


@respx.mock
async def test_start_deep_link_shows_event_and_join_button(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/start e_7"))

    text = sent_texts(send)[-1]
    assert "Игровой день" in text
    assert "07.12.2026, пн, 19:00" in text
    assert "Клуб на Тестовой" in text and "Ведущий" in text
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
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
    post = respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(200, json=registration_json(41, "Волк"))
    )
    respx.get(f"{API_BASE}/api/events/7/participants").mock(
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
async def test_join_new_player_asks_name_then_registers(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
    post = respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Иван Петров")),
        ]
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    assert sent_texts(send)[-1] == ASK_NAME

    await feed(env.dp, env.bot, message_update("Иван Петров"))

    body = json_body(post.calls[-1])
    assert body["player"] == {"tg_id": 111, "name": "Иван Петров"}
    assert post.call_count == 2
    text = sent_texts(send)[-1]
    assert text.startswith("Записал: Иван Петров.")
    assert "/skip" in text


@respx.mock
async def test_single_word_answer_saved_as_nick(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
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
async def test_guest_registered_with_host_tg_id(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
    post = respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
            httpx.Response(201, json=registration_json(43, "Гость Петя", kind="guest")),
        ]
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Игрок"))
    await feed(env.dp, env.bot, message_update("Гость Петя"))

    guest_body = json_body(post.calls[-1])
    assert guest_body["kind"] == "guest"
    assert guest_body["guest_of_tg_id"] == 111
    assert guest_body["player"] == {"name": "Гость Петя"}
    assert "Записал гостя: Гость Петя." in sent_texts(send)[-1]


@respx.mock
async def test_guest_without_name_not_created(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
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
    await feed(env.dp, env.bot, message_update("   "))

    assert sent_texts(send)[-1] == GUEST_EMPTY


@respx.mock
async def test_skip_closes_dialog(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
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

    assert sent_texts(send)[-1] == SKIP_DONE
    calls_before = post.call_count
    await feed(env.dp, env.bot, message_update("Петя"))
    assert post.call_count == calls_before  # состояние очищено, гость не создаётся
    assert "Не понял" in sent_texts(send)[-1]


@respx.mock
async def test_cancel_deletes_registration(env: Any) -> None:
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
    respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
        ]
    )
    delete = respx.delete(f"{API_BASE}/api/events/7/registrations/42").mock(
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
    respx.get(f"{API_BASE}/api/events/7").mock(
        return_value=httpx.Response(200, json=event_json())
    )
    respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок")),
            httpx.Response(200, json=registration_json(42, "Игрок")),
        ]
    )
    delete = respx.delete(f"{API_BASE}/api/events/7/registrations/42").mock(
        return_value=httpx.Response(200, json=registration_json(42, "Игрок", status="cancelled"))
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Игрок"))
    await feed(env.dp, env.bot, message_update("Не смогу"))

    assert delete.called
    assert sent_texts(send)[-1] == CANCEL_DONE
