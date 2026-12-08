"""Тесты обработчиков лички: deep-link, запись в один шаг, отмена."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.texts import ASK_NAME, CANCEL_DONE, GREETING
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
    player_json,
    registration_json,
    sent_texts,
    settings,
    tg_message,
    tg_ok,
)

EVENT = f"{API_BASE}/api/events/7"
REGISTRATIONS = f"{EVENT}/registrations"
REGISTRATION = f"{REGISTRATIONS}/42"

# event_json: старт 07.12.2026 19:00+03:00, конца нет, площадка «Клуб на Тестовой».
CONFIRMATION = (
    "Вы записаны: 07.12, понедельник 19:00, Клуб на Тестовой. "
    "Если планы изменятся, откройте карточку игры и нажмите «Отменить запись»."
)
CARD_REGISTERED = (
    "Игровой день\n07.12, понедельник\n19:00\nСпорт\nКлуб на Тестовой\n"
    "Ведущий: Ведущий\n\nВы записаны."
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
    assert text.splitlines() == [
        "Игровой день",
        "07.12, понедельник",
        "19:00",
        "Спорт",
        "Клуб на Тестовой",
        "Ведущий: Ведущий",
        "",
        "Запись открыта.",
    ]
    markup = json.loads(form(send.calls[-1])["reply_markup"])
    assert markup["inline_keyboard"][0][0]["callback_data"] == "join:7"
    assert markup["inline_keyboard"][0][0]["text"] == "Записаться"
    assert markup["inline_keyboard"][-1][0]["callback_data"] == "menu:main"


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
async def test_join_known_nick_player_gets_single_confirmation(env: Any) -> None:
    """Известный игрок: одно сообщение-подтверждение, вопросов нет."""
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(
            201, json=registration_json(42, "Волк", player=player_json(nick="Волк"))
        )
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))

    assert post.call_count == 1
    assert sent_texts(send) == [CONFIRMATION, CARD_REGISTERED]
    assert ASK_NAME not in sent_texts(send)
    assert "Во сколько" not in sent_texts(send)[0]
    assert "гост" not in sent_texts(send)[0].lower()


@respx.mock
async def test_join_new_player_asks_nick_then_confirms(env: Any) -> None:
    """Новый игрок: один вопрос о нике, затем то же подтверждение."""
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок 9")),
            httpx.Response(200, json=registration_json(42, "Волк")),
        ]
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    assert sent_texts(send) == [ASK_NAME]

    await feed(env.dp, env.bot, message_update("Волк"))
    assert json_body(post.calls[-1])["player"] == {"tg_id": 111, "nick": "Волк"}
    assert sent_texts(send) == [ASK_NAME, CONFIRMATION, CARD_REGISTERED]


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
async def test_bot_never_creates_guest_after_confirmation(env: Any) -> None:
    """После подтверждения любой текст — «не понял», гостя бот не создаёт."""
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(
            201, json=registration_json(42, "Волк", player=player_json(nick="Волк"))
        )
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    calls_after_join = post.call_count
    for text in ("19:30", "Гость Петя"):
        await feed(env.dp, env.bot, message_update(text))

    assert post.call_count == calls_after_join
    assert [json_body(call)["kind"] for call in post.calls] == ["registered"]
    assert "Не понял" in sent_texts(send)[-1]


@respx.mock
async def test_skip_command_is_gone(env: Any) -> None:
    """«/skip» в личке больше не команда бота: отвечает как на прочий текст."""
    mock_event()
    post = respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(
            201, json=registration_json(42, "Волк", player=player_json(nick="Волк"))
        )
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("/skip"))

    assert post.call_count == 1
    assert "Не понял" in sent_texts(send)[-1]


@respx.mock
async def test_cancel_after_confirmation_deletes_registration(env: Any) -> None:
    """Слова «не смогу» сразу после подтверждения: состояние помнит запись."""
    mock_event()
    respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(
            201, json=registration_json(42, "Волк", player=player_json(nick="Волк"))
        )
    )
    delete = respx.delete(REGISTRATION).mock(
        return_value=httpx.Response(200, json=registration_json(42, "Волк", status="cancelled"))
    )
    mock_callback_answer()
    send = mock_telegram_send()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Не смогу"))

    assert delete.called
    assert sent_texts(send)[-1] == CANCEL_DONE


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
    await feed(env.dp, env.bot, message_update("Не смогу"))

    assert delete.called
    assert sent_texts(send)[-1] == CANCEL_DONE


@respx.mock
async def test_cancel_with_event_id_without_state(env: Any) -> None:
    """/cancel e_<id> без состояния: находит запись по tg_id и отменяет."""
    mock_event()
    respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(200, json=registration_json(42, "Волк"))
    )
    delete = respx.delete(REGISTRATION).mock(
        return_value=httpx.Response(200, json=registration_json(42, "Волк", status="cancelled"))
    )
    send = mock_telegram_send()

    await feed(env.dp, env.bot, message_update("/cancel e_7"))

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


# --- Группа: бот админ, ему виден весь текст чата, но отвечать он не должен ---

GROUP_CHAT = {"id": -100500, "type": "group", "title": "Клуб"}


def group_text(text: str, *, update_id: int = 1) -> dict[str, Any]:
    update = message_update(text, update_id=update_id)
    update["message"]["chat"] = GROUP_CHAT
    return update


def group_click(data: str, *, update_id: int = 2) -> dict[str, Any]:
    update = callback_update(data, update_id=update_id)
    update["callback_query"]["message"]["chat"] = GROUP_CHAT
    return update


def mock_get_me(username: str = "public_mafia_bot") -> respx.Route:
    return respx.post(f"{TG_BASE}/getMe").mock(
        return_value=httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "id": 42,
                    "is_bot": True,
                    "first_name": "Mafia",
                    "username": username,
                },
            },
        )
    )


@respx.mock
async def test_group_chatter_gets_no_reply(env: Any) -> None:
    send = mock_telegram_send()

    chatter = ("привет", "во сколько сбор?", "Не смогу", "/start", "/cancel", "/games")
    for index, text in enumerate(chatter):
        await feed(env.dp, env.bot, group_text(text, update_id=index + 1))

    assert sent_texts(send) == []


@respx.mock
async def test_group_join_button_opens_private_chat(env: Any) -> None:
    mock_get_me()
    answer = mock_callback_answer()
    send = mock_telegram_send()
    register = respx.post(REGISTRATIONS).mock(
        return_value=httpx.Response(201, json=registration_json(42, "Волк"))
    )

    await feed(env.dp, env.bot, group_click("join:7"))

    assert not register.called
    assert sent_texts(send) == []
    assert form(answer.calls[-1])["url"] == "https://t.me/public_mafia_bot?start=e_7"
