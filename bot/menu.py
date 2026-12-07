"""Экраны лички клуба: тексты и inline-клавиатуры без вызовов Telegram.

Дерево навигации:
``menu:main`` → «Расписание» / «Мои записи» / «Статистика»; из расписания и
«Моих записей» открывается карточка ``game:<id>:<origin>``, «← Назад» из неё
ведёт в ``menu:<origin>`` (s — расписание, r — мои записи, m — главное меню,
куда попадает deep-link).

Каждый экран — пара (текст, клавиатура): обработчики сами решают, отправить
её новым сообщением или отредактировать текущее.
"""

from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.schedule import (
    REGS_EMPTY,
    REGS_TITLE,
    SCHEDULE_EMPTY,
    SCHEDULE_TITLE,
    event_rows,
)
from bot.texts import (
    GAME_CLOSED,
    GAME_OPEN,
    GAME_REGISTERED,
    GREETING,
    event_card_text,
)

BACK_TEXT = "← Назад"
# origin карточки → экран, куда возвращает «← Назад».
ORIGIN_MENUS = {"s": "schedule", "r": "regs", "m": "main"}
DEFAULT_ORIGIN = "m"
JOIN_TEXT = "Записаться"
CANCEL_TEXT = "Отменить запись"


def back_button(*, to: str = "main") -> InlineKeyboardButton:
    """Кнопка возврата на экран ``menu:<to>``."""
    return InlineKeyboardButton(text=BACK_TEXT, callback_data=f"menu:{to}")


def back_only(*, to: str = "main") -> InlineKeyboardMarkup:
    """Клавиатура из одной кнопки «← Назад»."""
    return InlineKeyboardMarkup(inline_keyboard=[[back_button(to=to)]])


def main_screen() -> tuple[str, InlineKeyboardMarkup]:
    """Главное меню: три раздела кнопками, без упоминаний команд."""
    rows = [
        [InlineKeyboardButton(text="Расписание", callback_data="menu:schedule")],
        [InlineKeyboardButton(text="Мои записи", callback_data="menu:regs")],
        [InlineKeyboardButton(text="Статистика", callback_data="menu:stats")],
    ]
    return GREETING, InlineKeyboardMarkup(inline_keyboard=rows)


def schedule_screen(items: Any, tz: str) -> tuple[str, InlineKeyboardMarkup]:
    """Ближайшие игры кнопками; пустая неделя — фраза и «← Назад»."""
    rows = event_rows(items, tz, "s")
    if not rows:
        return SCHEDULE_EMPTY, back_only()
    rows.append([back_button()])
    return SCHEDULE_TITLE, InlineKeyboardMarkup(inline_keyboard=rows)


def regs_screen(items: Any, tz: str) -> tuple[str, InlineKeyboardMarkup]:
    """Только события, где игрок записан; пусто — фраза и «← Назад»."""
    rows = event_rows(items, tz, "r", only_registered=True)
    if not rows:
        return REGS_EMPTY, back_only()
    rows.append([back_button()])
    return REGS_TITLE, InlineKeyboardMarkup(inline_keyboard=rows)


def game_screen(
    event: dict[str, Any],
    tz: str,
    origin: str,
    *,
    status: str | None = None,
    registered: bool | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    """Карточка игры: шапка события, статус записи и кнопки записи/возврата.

    ``status`` и ``registered`` переопределяют состояние из API: так карточка
    сразу показывает «Запись отменена.» после кнопки отмены.
    """
    published = str(event.get("status")) == "published"
    is_registered = event.get("registered") is True if registered is None else registered
    if status is None:
        if not published:
            status = GAME_CLOSED
        elif is_registered:
            status = GAME_REGISTERED
        else:
            status = GAME_OPEN

    text = event_card_text(event, tz, status)
    rows: list[list[InlineKeyboardButton]] = []
    event_id = event.get("id")
    if published and isinstance(event_id, int):
        if is_registered:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=CANCEL_TEXT, callback_data=f"cancel:{event_id}:{origin}"
                    )
                ]
            )
        else:
            rows.append(
                [InlineKeyboardButton(text=JOIN_TEXT, callback_data=f"join:{event_id}")]
            )
    rows.append([back_button(to=ORIGIN_MENUS.get(origin, "main"))])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def stats_keyboard(base: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup:
    """Ряд периодов статистики (если есть) и «← Назад» в главное меню."""
    rows = [list(row) for row in base.inline_keyboard] if base is not None else []
    rows.append([back_button()])
    return InlineKeyboardMarkup(inline_keyboard=rows)
