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
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from bot.api import ApiClient, ApiError
from bot.config import DEFAULT_MEDIA_ROOT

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

# Лимит подписи к фото в Telegram — 1024 «символа» UTF-16: эмодзи и прочие
# символы вне BMP там занимают две единицы. len(text) считает кодпоинты Python
# и для текста с эмодзи даёт меньше, чем увидит Telegram: такая подпись не
# влезет, хотя проверка len() её пропустила.
CAPTION_LIMIT = 1024


def caption_fits(text: str) -> bool:
    """Влезает ли текст в подпись к фото (длина в единицах UTF-16)."""
    return len(text.encode("utf-16-le")) // 2 <= CAPTION_LIMIT


def payload_int(payload: dict[str, Any], key: str) -> int | None:
    """Число из payload (message_id, thread_id): мусор считаем отсутствием."""
    value = payload.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def photo_path(row: OutboxRow) -> str | None:
    """Путь обложки из ``payload["photo"]`` (относительно MEDIA_ROOT)."""
    photo = row.payload.get("photo")
    if not isinstance(photo, dict):
        return None
    path = photo.get("path")
    return path if isinstance(path, str) and path else None


def photo_file(media_root: Path | str, path: str) -> Path | None:
    """Файл обложки на диске или None, если его нет."""
    file_path = Path(media_root) / path
    return file_path if file_path.is_file() else None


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
    """Что известно о посте: id сообщений для правки и топик для отправки."""

    message_id: int | None = None
    photo_message_id: int | None = None
    thread_id: int | None = None


@dataclass
class PublicationCache:
    """Кэш ``publications`` (message_id/photo_message_id/thread_id) поллера."""

    api: ApiClient
    _posts: dict[tuple[int, int, str], PostInfo] = field(default_factory=dict)

    async def info(self, row: OutboxRow) -> PostInfo:
        key = (row.event_id or 0, row.target_id, row.kind)
        if key in self._posts:
            return self._posts[key]
        info = PostInfo()
        info.message_id = payload_int(row.payload, "message_id")
        info.photo_message_id = payload_int(row.payload, "photo_message_id")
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
                if publication.get("photo_message_id") is not None:
                    info.photo_message_id = int(publication["photo_message_id"])
                if publication.get("thread_id") is not None:
                    info.thread_id = int(publication["thread_id"])
        self._posts[key] = info
        return info

    def remember(
        self,
        row: OutboxRow,
        message_id: int | None,
        thread_id: int | None = None,
        photo_message_id: int | None = None,
    ) -> None:
        key = (row.event_id or 0, row.target_id, row.kind)
        current = self._posts.get(key, PostInfo())
        self._posts[key] = PostInfo(
            message_id=message_id if message_id is not None else current.message_id,
            photo_message_id=(
                photo_message_id if photo_message_id is not None else current.photo_message_id
            ),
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


async def _delete_message(bot: Bot, chat_id: int, message_id: int, *, what: str) -> None:
    """Удалить сообщение, не падая, если его уже нет."""
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except TelegramBadRequest as exc:
        log.warning(
            "outbox: %s сообщение %s не удалилось: %s", what, message_id, str(exc)[:120]
        )


async def _send_photo_post(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    text: str,
    markup: InlineKeyboardMarkup | None,
    thread_id: int | None,
    path: str,
    media_root: Path | str,
) -> tuple[int, int | None] | None:
    """Первый постинг с обложкой: подпись, если влезает, иначе фото и текст.

    Возвращает (id текстового сообщения, id фото-сообщения или None). Если файла
    обложки нет — строка помечается failed, возвращается None.
    """
    source = photo_file(media_root, path)
    if source is None:
        await api.outbox_fail(row.id, f"обложка не найдена: {path}")
        log.warning("outbox: строка %s — обложка не найдена: %s", row.id, path)
        return None

    if caption_fits(text):
        sent = await bot.send_photo(
            chat_id=row.chat_id,
            photo=FSInputFile(source),
            caption=text,
            message_thread_id=thread_id,
            reply_markup=markup,
        )
        await api.outbox_done(row.id, sent.message_id)
        return sent.message_id, None

    photo_sent = await bot.send_photo(
        chat_id=row.chat_id,
        photo=FSInputFile(source),
        message_thread_id=thread_id,
    )
    sent = await bot.send_message(
        chat_id=row.chat_id,
        text=text,
        message_thread_id=thread_id,
        reply_markup=markup,
        disable_web_page_preview=True,
    )
    await api.outbox_done(row.id, sent.message_id, photo_sent.message_id)
    return sent.message_id, photo_sent.message_id


async def _switch_photo_to_split(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    text: str,
    markup: InlineKeyboardMarkup | None,
    thread_id: int | None,
    path: str,
    media_root: Path | str,
    old_photo_message_id: int,
) -> tuple[int, int | None] | None:
    """Текст вырос сверх лимита подписи: новое фото без подписи и новый текст.

    Старое фото-сообщение (в режиме подписи это ``message_id``) убираем, в API
    уходят новые номера. Обратный переход не делаем: остаёмся в раздельном режиме.
    """
    source = photo_file(media_root, path)
    if source is None:
        await api.outbox_fail(row.id, f"обложка не найдена: {path}")
        log.warning("outbox: строка %s — обложка не найдена: %s", row.id, path)
        return None

    photo_sent = await bot.send_photo(
        chat_id=row.chat_id,
        photo=FSInputFile(source),
        message_thread_id=thread_id,
    )
    sent = await bot.send_message(
        chat_id=row.chat_id,
        text=text,
        message_thread_id=thread_id,
        reply_markup=markup,
        disable_web_page_preview=True,
    )
    await _delete_message(bot, row.chat_id, old_photo_message_id, what="старое фото")
    await api.outbox_done(row.id, sent.message_id, photo_sent.message_id)
    return sent.message_id, photo_sent.message_id


async def _edit_caption_post(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    text: str,
    markup: InlineKeyboardMarkup | None,
    message_id: int,
) -> bool:
    """Правка подписи фото. False — сообщение потеряно (редактировать нельзя)."""
    try:
        await bot.edit_message_caption(
            chat_id=row.chat_id,
            message_id=message_id,
            caption=text,
            reply_markup=markup,
        )
    except TelegramBadRequest as exc:
        description = str(exc).lower()
        if NOT_MODIFIED in description:
            await api.outbox_done(row.id, message_id)
            return True
        if any(marker in description for marker in CANNOT_EDIT):
            return False
        raise
    await api.outbox_done(row.id, message_id)
    return True


async def _publish_content(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    text: str,
    media_root: Path | str,
) -> None:
    """Пост свободным текстом: отправить или поправить сообщение в канале.

    Адресация — из payload: ``message_id`` (значит, пост уже отправлен),
    ``photo_message_id`` (фото ушло отдельным сообщением) и ``thread_id`` (ветка
    форума). Кэш публикаций событий тут не нужен: у контент-поста нет события.
    """
    message_id = payload_int(row.payload, "message_id")
    thread_id = payload_int(row.payload, "thread_id")
    photo_message_id = payload_int(row.payload, "photo_message_id")
    path = photo_path(row)

    if path is None:
        await _publish_content_text(
            row, bot=bot, api=api, text=text, message_id=message_id, thread_id=thread_id
        )
        return

    if message_id is None:
        sent = await _send_photo_post(
            row,
            bot=bot,
            api=api,
            text=text,
            markup=None,
            thread_id=thread_id,
            path=path,
            media_root=media_root,
        )
        if sent is not None:
            log.info(
                "outbox: content с обложкой отправлен строка=%s post=%s message_id=%s "
                "photo_message_id=%s",
                row.id,
                payload_int(row.payload, "post_id"),
                sent[0],
                sent[1],
            )
        return

    if photo_message_id is None:
        if caption_fits(text):
            changed = await _edit_caption_post(
                row, bot=bot, api=api, text=text, markup=None, message_id=message_id
            )
            if not changed:
                # Сообщение удалили в канале: пост не воскрешаем повторной отправкой.
                await api.outbox_done(row.id, message_id)
                log.warning(
                    "outbox: content подпись %s не отредактировать (удалено), строка=%s закрыта",
                    message_id,
                    row.id,
                )
                return
            log.info(
                "outbox: content подпись обновлена строка=%s message_id=%s", row.id, message_id
            )
            return

        sent = await _switch_photo_to_split(
            row,
            bot=bot,
            api=api,
            text=text,
            markup=None,
            thread_id=thread_id,
            path=path,
            media_root=media_root,
            old_photo_message_id=message_id,
        )
        if sent is not None:
            log.info(
                "outbox: content переведён в раздельный режим строка=%s старый=%s новый=%s "
                "фото=%s",
                row.id,
                message_id,
                sent[0],
                sent[1],
            )
        return

    await _edit_content_text(row, bot=bot, api=api, text=text, message_id=message_id)


async def _publish_content_text(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    text: str,
    message_id: int | None,
    thread_id: int | None,
) -> None:
    """Контент-пост без обложки: прежнее поведение (send или edit текста)."""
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

    await _edit_content_text(row, bot=bot, api=api, text=text, message_id=message_id)


async def _edit_content_text(
    row: OutboxRow, *, bot: Bot, api: ApiClient, text: str, message_id: int
) -> None:
    """Правка текстового сообщения контент-поста (фото не трогаем)."""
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
    """Снятие контент-поста: удалить текстовое и фото-сообщение.

    Идемпотентно: если сообщение уже удалено (или удалить нельзя потому, что его
    нет), строка всё равно закрывается успешно — повторный DELETE поста не должен
    оставлять вечно падающую строку outbox. ``photo_message_id`` берётся из
    payload: он есть там, где фото ушло отдельным сообщением.
    """
    message_ids: list[int] = []
    for key in ("message_id", "photo_message_id"):
        value = payload_int(row.payload, key)
        if value is not None and value not in message_ids:
            message_ids.append(value)

    if not message_ids:
        await api.outbox_done(row.id, None)
        log.info("outbox: content_delete без message_id, строка=%s закрыта", row.id)
        return

    for message_id in message_ids:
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
        "outbox: content удалён строка=%s message_ids=%s chat=%s",
        row.id,
        message_ids,
        row.chat_id,
    )


async def _publish_players_with_photo(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    cache: PublicationCache,
    text: str,
    markup: InlineKeyboardMarkup | None,
    info: PostInfo,
    path: str,
    media_root: Path | str,
) -> None:
    """Пост участников с обложкой: отправка, подпись, раздельный режим, рост."""
    if info.message_id is None:
        sent = await _send_photo_post(
            row,
            bot=bot,
            api=api,
            text=text,
            markup=markup,
            thread_id=info.thread_id,
            path=path,
            media_root=media_root,
        )
        if sent is not None:
            cache.remember(row, sent[0], info.thread_id, sent[1])
            log.info(
                "outbox: players с обложкой отправлен строка=%s event=%s chat=%s "
                "message_id=%s photo_message_id=%s",
                row.id,
                row.event_id,
                row.chat_id,
                sent[0],
                sent[1],
            )
        return

    if info.photo_message_id is None and caption_fits(text):
        if await _edit_caption_post(
            row, bot=bot, api=api, text=text, markup=markup, message_id=info.message_id
        ):
            cache.remember(row, info.message_id, info.thread_id)
            log.info(
                "outbox: players подпись обновлена строка=%s event=%s message_id=%s",
                row.id,
                row.event_id,
                info.message_id,
            )
            return
        # Старое сообщение потеряно: переотправляем пост целиком и убираем старое.
        sent = await _send_photo_post(
            row,
            bot=bot,
            api=api,
            text=text,
            markup=markup,
            thread_id=info.thread_id,
            path=path,
            media_root=media_root,
        )
        if sent is not None:
            await _delete_message(bot, row.chat_id, info.message_id, what="старое фото")
            cache.remember(row, sent[0], info.thread_id, sent[1])
            log.info(
                "outbox: players с обложкой переотправлен строка=%s старый=%s новый=%s",
                row.id,
                info.message_id,
                sent[0],
            )
        return

    if info.photo_message_id is None:
        sent = await _switch_photo_to_split(
            row,
            bot=bot,
            api=api,
            text=text,
            markup=markup,
            thread_id=info.thread_id,
            path=path,
            media_root=media_root,
            old_photo_message_id=info.message_id,
        )
        if sent is not None:
            cache.remember(row, sent[0], info.thread_id, sent[1])
            log.info(
                "outbox: players переведён в раздельный режим строка=%s старый=%s новый=%s "
                "фото=%s",
                row.id,
                info.message_id,
                sent[0],
                sent[1],
            )
        return

    # Раздельный режим: правим только текст, фото-сообщение не трогаем.
    try:
        await bot.edit_message_text(
            chat_id=row.chat_id,
            message_id=info.message_id,
            text=text,
            reply_markup=markup,
            disable_web_page_preview=True,
        )
        await api.outbox_done(row.id, info.message_id)
        cache.remember(row, info.message_id, info.thread_id, info.photo_message_id)
        log.info(
            "outbox: players текст обновлён строка=%s event=%s message_id=%s",
            row.id,
            row.event_id,
            info.message_id,
        )
        return
    except TelegramBadRequest as exc:
        description = str(exc).lower()
        if NOT_MODIFIED in description:
            await api.outbox_done(row.id, info.message_id)
            cache.remember(row, info.message_id, info.thread_id, info.photo_message_id)
            log.info(
                "outbox: players без изменений строка=%s message_id=%s",
                row.id,
                info.message_id,
            )
            return
        if not any(marker in description for marker in CANNOT_EDIT):
            raise

    # Текстовое сообщение потеряно: новое и убрать старое, фото остаётся сверху.
    sent = await bot.send_message(
        chat_id=row.chat_id,
        text=text,
        message_thread_id=info.thread_id,
        reply_markup=markup,
        disable_web_page_preview=True,
    )
    await _delete_message(bot, row.chat_id, info.message_id, what="старый текст")
    await api.outbox_done(row.id, sent.message_id, info.photo_message_id)
    cache.remember(row, sent.message_id, info.thread_id, info.photo_message_id)
    log.info(
        "outbox: players текст переотправлен строка=%s старый=%s новый=%s",
        row.id,
        info.message_id,
        sent.message_id,
    )


async def process_row(
    row: OutboxRow,
    *,
    bot: Bot,
    api: ApiClient,
    cache: PublicationCache,
    username: UsernameProvider,
    media_root: Path | str = Path(DEFAULT_MEDIA_ROOT),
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
        await _publish_content(row, bot=bot, api=api, text=text, media_root=media_root)
        return

    info = await cache.info(row)
    if row.kind == "announce":
        bot_username = await username()
        markup = join_markup(bot_username, row.event_id)
        path = photo_path(row)
        if path is not None:
            sent = await _send_photo_post(
                row,
                bot=bot,
                api=api,
                text=text,
                markup=markup,
                thread_id=info.thread_id,
                path=path,
                media_root=media_root,
            )
            if sent is not None:
                cache.remember(row, sent[0], info.thread_id, sent[1])
                log.info(
                    "outbox: announce с обложкой отправлен строка=%s event=%s chat=%s "
                    "message_id=%s photo_message_id=%s",
                    row.id,
                    row.event_id,
                    row.chat_id,
                    sent[0],
                    sent[1],
                )
            return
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
        path = photo_path(row)
        if path is not None:
            await _publish_players_with_photo(
                row,
                bot=bot,
                api=api,
                cache=cache,
                text=text,
                markup=markup,
                info=info,
                path=path,
                media_root=media_root,
            )
            return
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
        await _delete_message(bot, row.chat_id, message_id, what="старое")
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
    media_root: Path | str = Path(DEFAULT_MEDIA_ROOT),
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
                await process_row(
                    row,
                    bot=bot,
                    api=api,
                    cache=cache,
                    username=username,
                    media_root=media_root,
                )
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
