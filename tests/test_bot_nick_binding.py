"""Ник спрашивается один раз: связка tg_id ↔ ник в диалоге записи.

Ответ регистрации несёт объект ``player`` с ``has_nick``: пока ника нет —
бот спрашивает и сохраняет его на игроке, дальше узнаёт игрока по tg_id.
После ника сразу одно подтверждение записи — без вопросов о времени и госте.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from bot.texts import ALREADY_REGISTERED, ASK_NAME, NICK_TAKEN
from tests.bot_helpers import (
    API_BASE,
    TG_BASE,
    api_client,
    callback_update,
    event_json,
    feed,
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

EVENT_7 = f"{API_BASE}/api/events/7"
REG_7 = f"{EVENT_7}/registrations"
EVENT_8 = f"{API_BASE}/api/events/8"
REG_8 = f"{EVENT_8}/registrations"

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


def mock_telegram() -> respx.Route:
    send = respx.post(f"{TG_BASE}/sendMessage").mock(return_value=tg_message())
    respx.post(f"{TG_BASE}/answerCallbackQuery").mock(return_value=tg_ok())
    return send


def mock_event(event_id: int = 7) -> respx.Route:
    return respx.get(f"{API_BASE}/api/events/{event_id}").mock(
        return_value=httpx.Response(200, json=event_json(event_id))
    )


@respx.mock
async def test_new_player_asked_once_and_nick_saved(env: Any) -> None:
    """(а) новый игрок без ника: вопрос задан один раз, ник сохранён, затем подтверждение."""
    mock_event()
    post = respx.post(REG_7).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок 9")),
            httpx.Response(200, json=registration_json(42, "Волк")),
        ]
    )
    send = mock_telegram()

    await feed(env.dp, env.bot, callback_update("join:7"))

    # Идентичность — только tg_id: подсказка из профиля не создаёт ник.
    assert json_body(post.calls[0])["player"] == {"tg_id": 111}
    assert sent_texts(send)[-1] == ASK_NAME

    await feed(env.dp, env.bot, message_update("Волк"))

    assert post.call_count == 2
    assert json_body(post.calls[-1])["player"] == {"tg_id": 111, "nick": "Волк"}
    assert sent_texts(send) == [ASK_NAME, CONFIRMATION, CARD_REGISTERED]
    # Вопрос прозвучал ровно один раз за весь диалог.
    assert sent_texts(send).count(ASK_NAME) == 1


@respx.mock
async def test_second_event_skips_question_when_nick_known(env: Any) -> None:
    """(б) тот же игрок на другом событии: вопроса нет, сразу подтверждение."""
    mock_event(7)
    mock_event(8)
    post_7 = respx.post(REG_7).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок 9")),
            httpx.Response(
                200, json=registration_json(42, "Волк", player=player_json(nick="Волк"))
            ),
        ]
    )
    post_8 = respx.post(REG_8).mock(
        return_value=httpx.Response(
            201,
            json=registration_json(
                43, "Волк", event_id=8, player=player_json(nick="Волк")
            ),
        )
    )
    send = mock_telegram()

    await feed(env.dp, env.bot, callback_update("join:7"))
    assert sent_texts(send)[-1] == ASK_NAME
    await feed(env.dp, env.bot, message_update("Волк"))
    assert post_7.call_count == 2

    await feed(env.dp, env.bot, callback_update("join:8"))

    assert post_8.called, "регистрация на втором событии должна быть создана"
    assert json_body(post_8.calls[-1])["player"] == {"tg_id": 111}
    assert sent_texts(send).count(ASK_NAME) == 1, "вопрос о нике был только на первом событии"
    assert sent_texts(send)[-2] == CONFIRMATION
    assert sent_texts(send)[-1] == CARD_REGISTERED


@respx.mock
@pytest.mark.parametrize("has_nick", [True, False])
async def test_repeat_join_on_same_event_says_already_registered(
    env: Any, has_nick: bool
) -> None:
    """(в) повторное нажатие на том же событии: «вы уже записаны», без вопросов."""
    mock_event()
    respx.post(REG_7).mock(
        return_value=httpx.Response(
            200,
            json=registration_json(
                42, "Волк", player=player_json(nick="Волк" if has_nick else None)
            ),
        )
    )
    respx.get(f"{EVENT_7}/participants").mock(
        return_value=httpx.Response(200, json={"total": 1, "items": [{"id": 42}]})
    )
    send = mock_telegram()

    await feed(env.dp, env.bot, callback_update("join:7"))

    assert sent_texts(send)[-1] == ALREADY_REGISTERED.format(seat=", место 1")
    assert ASK_NAME not in sent_texts(send)


@respx.mock
async def test_existing_player_with_tg_id_and_empty_nick_is_asked(env: Any) -> None:
    """(г) у игрока есть tg_id, но ник пуст: вопрос задан и ник сохранён."""
    mock_event()
    post = respx.post(REG_7).mock(
        side_effect=[
            httpx.Response(
                201,
                json=registration_json(
                    42, "Игрок 9", player=player_json(nick=None, has_nick=False)
                ),
            ),
            httpx.Response(200, json=registration_json(42, "Волк")),
        ]
    )
    send = mock_telegram()

    await feed(env.dp, env.bot, callback_update("join:7"))
    assert sent_texts(send)[-1] == ASK_NAME

    await feed(env.dp, env.bot, message_update("Волк"))
    assert json_body(post.calls[-1])["player"] == {"tg_id": 111, "nick": "Волк"}
    assert sent_texts(send)[-2] == CONFIRMATION
    assert sent_texts(send)[-1] == CARD_REGISTERED


@respx.mock
async def test_taken_nick_asks_for_another(env: Any) -> None:
    """409 на занятом нике: просим другой и не выходим из шага имени."""
    mock_event()
    post = respx.post(REG_7).mock(
        side_effect=[
            httpx.Response(201, json=registration_json(42, "Игрок 9")),
            httpx.Response(409, json={"detail": "ник уже занят: Волк"}),
            httpx.Response(200, json=registration_json(42, "Волк2")),
        ]
    )
    send = mock_telegram()

    await feed(env.dp, env.bot, callback_update("join:7"))
    await feed(env.dp, env.bot, message_update("Волк"))
    assert sent_texts(send)[-1] == NICK_TAKEN

    await feed(env.dp, env.bot, message_update("Волк2"))
    assert json_body(post.calls[-1])["player"] == {"tg_id": 111, "nick": "Волк2"}
    assert sent_texts(send)[-2] == CONFIRMATION
