"""Точка входа сервиса бота: ``python -m bot``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, User

from bot.api import ApiClient
from bot.config import Settings
from bot.handlers import build_router
from bot.outbox import outbox_loop
from bot.telegram_session import HttpxSession

log = logging.getLogger("bot")

HEARTBEAT_PATH = Path(tempfile.gettempdir()) / "bot-heartbeat"
POLLING_RETRY_SECONDS = 5.0


def redact(text: str, token: str) -> str:
    """Убирает токен из любого текста, который может попасть в лог."""
    return text.replace(token, "<token>") if token else text


class BotUsername:
    """Username бота через getMe; кэшируется, при сбое остаётся пустым."""

    def __init__(self, bot: Bot, fallback: str = "") -> None:
        self._bot = bot
        self._fallback = fallback
        self._value: str | None = None

    async def __call__(self) -> str:
        if self._value is None:
            try:
                me: User = await self._bot.get_me()
                self._value = me.username or self._fallback
            except Exception as exc:  # noqa: BLE001 - без username живём, кнопка без ссылки
                log.warning(
                    "getMe не удался (%s): deep-link будет без username",
                    type(exc).__name__,
                )
                self._value = self._fallback
        return self._value


COMMANDS = (
    BotCommand(command="start", description="Записаться на игру из анонса"),
    BotCommand(command="games", description="Ближайшие игры на неделю"),
    BotCommand(command="stats", description="Моя статистика: игры, победы, роли"),
    BotCommand(command="cancel", description="Отменить запись"),
)


async def publish_commands(bot: Bot) -> None:
    """Публикует меню команд в Telegram; сбой не мешает поллингу."""
    try:
        await bot.set_my_commands(list(COMMANDS))
    except Exception as exc:  # noqa: BLE001 - меню не критично для записи
        log.warning("меню команд не опубликовано: %s", type(exc).__name__)


async def run() -> None:
    settings = Settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx на INFO печатает URL запроса, а в нём — токен бота. Гасим.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    bot = Bot(token=settings.telegram_public_bot_token, session=HttpxSession())
    api = ApiClient(settings.api_base_url, settings.admin_api_token)
    username = BotUsername(bot, settings.telegram_public_bot_username)
    await publish_commands(bot)
    dispatcher = Dispatcher(storage=MemoryStorage(), api=api, settings=settings)
    dispatcher.include_router(build_router())

    HEARTBEAT_PATH.write_text("0", encoding="utf-8")
    outbox_task = asyncio.create_task(
        outbox_loop(
            api=api,
            bot=bot,
            username=username,
            interval=settings.outbox_interval_seconds,
            limit=settings.outbox_limit,
            heartbeat_path=HEARTBEAT_PATH,
            media_root=settings.media_root,
        )
    )
    log.info(
        "polling: старт long polling Telegram, outbox каждые %.1f с",
        settings.outbox_interval_seconds,
    )
    try:
        while True:
            try:
                # close_bot_session=False: сессия общая с outbox-циклом, а
                # start_polling закрывает её при остановке — после сетевого сбоя
                # повторный запуск падал на «client has been closed» и глушил outbox.
                await dispatcher.start_polling(
                    bot, handle_signals=False, close_bot_session=False
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - падение Telegram не убивает сервис
                reason = redact(f"{type(exc).__name__}: {exc}", bot.token)[:200]
                log.error("polling: Telegram недоступен: %s; повтор через 5 с", reason)
                await asyncio.sleep(POLLING_RETRY_SECONDS)
    finally:
        outbox_task.cancel()
        with contextlib.suppress(BaseException):
            await outbox_task
        await bot.session.close()
        await api.aclose()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
