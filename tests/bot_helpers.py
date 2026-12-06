"""Общие помощники тестов бота: поддельные Telegram/API через respx."""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from email.parser import BytesParser
from email.policy import default as email_policy
from typing import Any
from urllib.parse import parse_qs

import httpx
import respx
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Update

from bot.api import ApiClient
from bot.config import Settings
from bot.handlers import build_router
from bot.telegram_session import HttpxSession

TG_TOKEN = "42:TEST"
TG_BASE = f"https://api.telegram.org/bot{TG_TOKEN}"
API_BASE = "http://api.test"
ADMIN_TOKEN = "test-admin-token"
USER_ID = 111


def settings() -> Settings:
    return Settings(
        telegram_public_bot_token=TG_TOKEN,
        api_base_url=API_BASE,
        admin_api_token=ADMIN_TOKEN,
        app_tz="Europe/Minsk",
    )


def api_client() -> ApiClient:
    return ApiClient(API_BASE, ADMIN_TOKEN)


def make_bot() -> Bot:
    return Bot(token=TG_TOKEN, session=HttpxSession())


def make_dispatcher(api: ApiClient, cfg: Settings) -> Dispatcher:
    dispatcher = Dispatcher(storage=MemoryStorage(), api=api, settings=cfg)
    dispatcher.include_router(build_router())
    return dispatcher


def event_json(event_id: int = 7, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": event_id,
        "title": "Игровой день",
        "kind": "game_day",
        "format": "sport",
        "starts_at": "2026-12-07T19:00:00+03:00",
        "ends_at": None,
        "venue": "Клуб на Тестовой",
        "host_name": "Ведущий",
        "capacity": 12,
        "tables_count": 1,
        "table_capacities": None,
        "cta_text": None,
        "status": "published",
        "notes": None,
        "participants": [],
        "publications": [],
    }
    payload.update(overrides)
    return payload


def player_json(
    player_id: int = 9,
    *,
    tg_id: int | None = USER_ID,
    nick: str | None = None,
    display: str | None = None,
    has_nick: bool | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Объект ``player`` ответа регистрации; has_nick по умолчанию — из ника."""
    payload: dict[str, Any] = {
        "id": player_id,
        "tg_id": tg_id,
        "nick": nick,
        "display": display if display is not None else (nick or f"Игрок {player_id}"),
        "has_nick": bool(nick) if has_nick is None else has_nick,
    }
    payload.update(overrides)
    return payload


def registration_json(
    reg_id: int = 42,
    display: str = "Волк",
    *,
    player: dict[str, Any] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": reg_id,
        "event_id": 7,
        "player_id": 9,
        "kind": "registered",
        "is_anonymous": False,
        "display": display,
        "anon_seq": None,
        "status": "registered",
        "source": "bot_dm",
        "seat_no": None,
        "table_no": 1,
        "arrival_time": None,
        "created_at": "2026-12-06T10:00:00+00:00",
        "player": player if player is not None else player_json(display=display),
    }
    payload.update(overrides)
    return payload


def tg_message(message_id: int = 1001, chat_id: int = USER_ID) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ok": True,
            "result": {
                "message_id": message_id,
                "date": 1_700_000_000,
                "chat": {"id": chat_id, "type": "private"},
                "text": "ok",
            },
        },
    )


def tg_ok(result: Any = None) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result if result is not None else True})


def message_update(text: str, *, user_id: int = USER_ID, update_id: int = 1) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": 10,
            "date": 1_700_000_000,
            "chat": {"id": user_id, "type": "private"},
            "from": {
                "id": user_id,
                "is_bot": False,
                "first_name": "Игрок",
                "language_code": "ru",
            },
            "text": text,
        },
    }


def callback_update(data: str, *, user_id: int = USER_ID, update_id: int = 2) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": user_id, "is_bot": False, "first_name": "Игрок"},
            "chat_instance": "chat-instance-1",
            "data": data,
            "message": {
                "message_id": 50,
                "date": 1_700_000_000,
                "chat": {"id": user_id, "type": "private"},
                "text": "анонс",
            },
        },
    }


async def feed(dispatcher: Dispatcher, bot: Bot, update: dict[str, Any]) -> None:
    await dispatcher.feed_update(bot, Update.model_validate(update))


def form(call: respx.models.Call) -> dict[str, str]:
    """Поля urlencoded-запроса к Telegram."""
    parsed = parse_qs(call.request.content.decode())
    return {key: values[0] for key, values in parsed.items()}


def sent_texts(route: respx.Route) -> list[str]:
    return [form(call).get("text", "") for call in route.calls]


def json_body(call: respx.models.Call) -> dict[str, Any]:
    body = json.loads(call.request.content.decode() or "{}")
    return body if isinstance(body, dict) else {}


def multipart(call: respx.models.Call) -> dict[str, Any]:
    """Поля multipart-запроса к Telegram: текстовые и файл (значения — байты)."""
    content_type = call.request.headers.get("content-type", "")
    raw = b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + call.request.content
    message = BytesParser(policy=email_policy).parsebytes(raw)
    fields: dict[str, Any] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if isinstance(name, str) and name:
            fields[name] = part.get_payload(decode=True)
    return fields


UsernameProvider = Callable[[], Coroutine[Any, Any, str]]


async def fixed_username() -> str:
    return "test_bot"
