"""Outbox-цикл: забирает pending из API и публикует/правит посты в Telegram."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.api import ApiClient, ApiError

log = logging.getLogger("bot.outbox")

UsernameProvider = Callable[[], Awaitable[str]]

NOT_MODIFIED = "message is not modified"
CANNOT_EDIT = ("message to edit not found", "message can't be edited", "message cannot be edited")
CANNOT_DELETE = (
    "message to delete not found",
    "message can't be deleted",
    "message cannot be deleted",
)

# kind контент-поста: свободный текст. Отправка — send, если message_id ещё нет,
# иначе edit. Снятие поста — отдельный kind: сообщение удаляется в канале.
CONTENT_KIND = "content"
CONTENT_DELETE_KIND = "content_delete"


def payload_int(payload: dict[str, Any], key: str) -> int | None:
    """Число из payload (message_id, thread_id): мусор считаем отсутствием."""
    value = payload.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass(frozen=True)
class OutboxRow:
    """Строка очереди в терминах контракта API."""

    id: int
    event_id: int | None
    target_id: int
    chat_id: int
    kind: str
    payload: dict[str, Any]
    attempts: int = 0

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> OutboxRow:
        payload = data.get("payload")
        return cls(
            id=int(data.get("id") or 0),
            event_id=int(data["event_id"]) if data.get("event_id") is not None else None,
            target_id=int(data.get("target_id") or 0),
            chat_id=int(data.get("chat_id") or 0),
            kind=str(data.get("kind") or ""),
            payload=payload if isinstance(payload, dict) else {},
            attempts=int(data.get("attempts") or 0),
        )

    @property
    def text(self) -> str:
        value = self.payload.get("text")
        return value if isinstance(value, str) else ""


@dataclass
class PostInfo:
    """Что известно о посте: id сообщения для правки и топик для отправки."""

    message_id: int | None = None
    thread_id: int | None = None


@dataclass
class PublicationCache:
    """Кэш ``publications`` (message_id/thread_id) на время жизни поллера."""

    api: ApiClient
    _posts: dict[tuple[int, int, str], PostInfo] = field(default_factory=dict)

    async def info(self, row: OutboxRow) -> PostInfo:
        key = (row.event_id or 0, row.target_id, row.kind)
        if key in self._posts:
            return self._posts[key]
        info = PostInfo()
        payload_message_id = row.payload.get("message_id")
        if isinstance(payload_message_id, int):
            info.message_id = payload_message_id
        if row.event_id is not None:
            try:
                event = await self.api.get_event(row.event_id)
            except ApiError as exc:
                log.warning("outbox: не прочитал публикации event=%s: %s", row.event_id, exc.detail)
                event = {}
            for publication in event.get("publications") or []:
                if not isinstance(publication, dict):
                    continue
                if publication.get("kind") != row.kind:
                    continue
                if int(publication.get("target_id") or 0) != row.target_id:
                    continue
                if publication.get("message_id") is not None:
                    info.message_id = int(publication["message_id"])
                if publication.get("thread_id") is not None:
                    info.thread_id = int(publication["thread_id"])
        self._posts[key] = info
        return info

    def remember(
        self, row: OutboxRow, message_id: int | None, thread_id: int | None = None
    ) -> None:
        key = (row.event_id or 0, row.target_id, row.kind)
        current = self._posts.get(key, PostInfo())
        self._posts[key] = PostInfo(
            message_id=message_id if message_id is not None else current.message_id,
            thread_id=thread_id if thread_id is not None else current.thread_id,
        )


def deep_link(bot_username: str, event_id: int) -> str:
    return f"https://t.me/{bot_username}?start=e_{event_id}"


def join_markup(bot_username: str, event_id: int | None) -> InlineKeyboardMarkup | None:
    if not bot_username or event_id is None:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Записаться", url=deep_link(bot_username, event_id))]
        ]
    )


async def _publish_content(
    row: OutboxRow, *, bot: Bot, api: ApiClient, text: str
) -> None:
    """Пост свободным текстом: отправить или поправить сообщение в канале.

    Адресация — из payload: ``message_id`` (значит, пост уже отправлен) и
    ``thread_id`` (ветка форума). Кэш публикаций событий тут не нужен и вреден:
    у контент-поста нет ни события, ни уникального kind.
    """
    message_id = payload_int(row.payload, "message_id")
    thread_id = payload_int(row.payload, "thread_id")
    if message_id is None:
        sent = await bot.send_message(
            chat_id=row.chat_id,
            text=text,
            message_thread_id=thread_id,
            disable_web_page_preview=True,
        )
        await api.outbox_done(row.id, sent.message_id)
        log.info(
            "outbox: content отправлен строка=%s post=%s chat=%s message_id=%s",
            row.id,
            payload_int(row.payload, "post_id"),
            row.chat_id,
            sent.message_id,
        )
        return

    try:
        await bot.edit_message_text(
            chat_id=row.chat_id,
            message_id=message_id,
            text=text,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        description = str(exc).lower()
        if NOT_MODIFIED in description:
            await api.outbox_done(row.id, message_id)
            log.info(
                "outbox: content без изменений строка=%s message_id=%s", row.id, message_id
            )
            return
        if any(marker in description for marker in CANNOT_EDIT):
            # Сообщение удалили в канале: пост не воскрешаем повторной отправкой,
            # правку считаем применённой к тому, чего уже нет.
            await api.outbox_done(row.id, message_id)
            log.warning(
                "outbox: content сообщение %s не отредактировать (удалено в канале), "
                "строка=%s закрыта",
                message_id,
                row.id,
            )
            return
        raise

    await api.outbox_done(row.id, message_id)
    log.info(
        "outbox: content обновлён строка=%s post=%s message_id=%s",
        row.id,
        payload_int(row.payload, "post_id"),
        message_id,
    )


async def _delete_content_message(row: OutboxRow, *, bot: Bot, api: ApiClient) -> None:
    """Снятие контент-поста: удалить сообщение в канале.

    Идемпотентно: если сообщение уже удалено (или удалить нельзя потому, что его
    нет), строка всё равно закрывается успешно — повторный DELETE поста не должен
    оставлять вечно падающую строку outbox.
    """
    message_id = payload_int(row.payload, "message_id")
    if message_id is None:
        await api.outbox_done(row.id, None)
        log.info("outbox: content_delete без message_id, строка=%s закрыта", row.id)
        return
    try:
        await bot.delete_message(chat_id=row.chat_id, message_id=message_id)
    except TelegramBadRequest as exc:
        description = str(exc).lower()
        if not any(marker in description for marker in CANNOT_DELETE):
            raise
        log.info(
            "outbox: сообщение %s уже удалено, строка=%s закрыта", message_id, row.id
        )
    await api.outbox_done(row.id, None)
    log.info(
        "outbox: content удалён строка=%s message_id=%s chat=%s",
        row.id,
        message_id,
        row.chat_id,
    )


async def process_row(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    cache: PublicationCache,
    username: UsernameProvider,
) -> None:
    """Отправляет или правит один пост; результат фиксирует через API."""
    text = row.text
    if row.attempts >= 3:
        await api.outbox_fail(row.id, "превышено число попыток")
        log.warning("outbox: строка %s исчерпала попытки (%s)", row.id, row.attempts)
        return

    if row.kind == CONTENT_DELETE_KIND:
        await _delete_content_message(row, bot=bot, api=api)
        return

    if not text.strip():
        await api.outbox_fail(row.id, "payload.text пустой")
        log.warning("outbox: строка %s без текста, помечена failed", row.id)
        return

    if row.kind == CONTENT_KIND:
        await _publish_content(row, bot=bot, api=api, text=text)
        return

    info = await cache.info(row)
    if row.kind == "announce":
        bot_username = await username()
        markup = join_markup(bot_username, row.event_id)
        sent = await bot.send_message(
            chat_id=row.chat_id,
            text=text,
            message_thread_id=info.thread_id,
            reply_markup=markup,
            disable_web_page_preview=True,
        )
        await api.outbox_done(row.id, sent.message_id)
        cache.remember(row, sent.message_id, info.thread_id)
        log.info(
            "outbox: announce отправлен строка=%s event=%s chat=%s message_id=%s",
            row.id,
            row.event_id,
            row.chat_id,
            sent.message_id,
        )
        return

    if row.kind == "players":
        # Пост один: в нём и шапка, и списки, поэтому кнопка записи живёт здесь.
        bot_username = await username()
        markup = join_markup(bot_username, row.event_id)
        if info.message_id is None:
            sent = await bot.send_message(
                chat_id=row.chat_id,
                text=text,
                message_thread_id=info.thread_id,
                reply_markup=markup,
                disable_web_page_preview=True,
            )
            await api.outbox_done(row.id, sent.message_id)
            cache.remember(row, sent.message_id, info.thread_id)
            log.info(
                "outbox: players отправлен строка=%s event=%s chat=%s message_id=%s",
                row.id,
                row.event_id,
                row.chat_id,
                sent.message_id,
            )
            return

        message_id = info.message_id
        try:
            await bot.edit_message_text(
                chat_id=row.chat_id,
                message_id=message_id,
                text=text,
                reply_markup=markup,
                disable_web_page_preview=True,
            )
            await api.outbox_done(row.id, message_id)
            cache.remember(row, message_id, info.thread_id)
            log.info(
                "outbox: players обновлён строка=%s event=%s chat=%s message_id=%s",
                row.id,
                row.event_id,
                row.chat_id,
                message_id,
            )
            return
        except TelegramBadRequest as exc:
            description = str(exc).lower()
            if NOT_MODIFIED in description:
                await api.outbox_done(row.id, message_id)
                cache.remember(row, message_id, info.thread_id)
                log.info(
                    "outbox: players без изменений строка=%s message_id=%s", row.id, message_id
                )
                return
            if not any(marker in description for marker in CANNOT_EDIT):
                raise

        # Старое сообщение потеряно: отправляем новое и убираем старое.
        sent = await bot.send_message(
            chat_id=row.chat_id,
            text=text,
            message_thread_id=info.thread_id,
            reply_markup=markup,
            disable_web_page_preview=True,
        )
        try:
            await bot.delete_message(chat_id=row.chat_id, message_id=message_id)
        except TelegramBadRequest as exc:
            log.warning(
                "outbox: старое сообщение %s не удалилось: %s", message_id, str(exc)[:120]
            )
        await api.outbox_done(row.id, sent.message_id)
        cache.remember(row, sent.message_id, info.thread_id)
        log.info(
            "outbox: players переотправлен строка=%s старый=%s новый=%s",
            row.id,
            message_id,
            sent.message_id,
        )
        return

    await api.outbox_fail(row.id, f"неизвестный kind: {row.kind[:50]}")
    log.warning("outbox: неизвестный kind=%s строка=%s", row.kind, row.id)


async def _safe_fail(api: ApiClient, row_id: int, error: str) -> None:
    try:
        await api.outbox_fail(row_id, error)
    except Exception as exc:  # noqa: BLE001 - фоновая задача не должна падать
        log.error("outbox: не смог пометить строку %s failed: %s", row_id, type(exc).__name__)


async def outbox_loop(
    *,
    api: ApiClient,
    bot: Bot,
    username: UsernameProvider,
    interval: float = 1.0,
    limit: int = 20,
    heartbeat_path: Path | None = None,
) -> None:
    """Вечный цикл: не падает от ошибок Telegram или API."""
    cache = PublicationCache(api=api)
    log.info("outbox: поллер запущен, интервал %.1f с", interval)
    while True:
        try:
            rows = await api.pending(limit=limit)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - API может быть временно недоступен
            log.warning("outbox: pending недоступен: %s", type(exc).__name__)
            rows = []

        for data in rows:
            row = OutboxRow.from_api(data)
            if not row.id:
                continue
            try:
                await process_row(row, bot=bot, api=api, cache=cache, username=username)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - падение Telegram не роняет поллер
                log.error(
                    "outbox: строка %s не отправлена: %s: %s",
                    row.id,
                    type(exc).__name__,
                    str(exc)[:200],
                )
                await _safe_fail(api, row.id, f"{type(exc).__name__}: {exc}")

        if heartbeat_path is not None:
            try:
                await asyncio.to_thread(
                    heartbeat_path.write_text, str(int(time.time())), encoding="utf-8"
                )
            except OSError:
                pass
        await asyncio.sleep(interval)
