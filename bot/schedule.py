"""Экраны «Расписание» и «Мои записи»: игры кнопками, без текстовых списков.

Одна кнопка на событие; подпись — «12.12, сб · 18:30 · Полуспорт · Аранская»,
у записанного игрока с префиксом «✅ ». Нажатие открывает карточку игры
(``game:<id>:<origin>``), поэтому экран помнит, куда вернуть «← Назад».
"""

from __future__ import annotations

from typing import Any

from aiogram.types import InlineKeyboardButton

from bot.texts import event_button_label

SCHEDULE_TITLE = "Ближайшие игры:"
SCHEDULE_EMPTY = "На ближайшую неделю игр пока нет."
REGS_TITLE = "Мои записи:"
REGS_EMPTY = "Вы пока никуда не записаны."


def events(items: Any) -> list[dict[str, Any]]:
    """Только словари событий: мусор из ответа API не ломает экран."""
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def registered_events(items: Any) -> list[dict[str, Any]]:
    """События, где игрок записан: ``registered=true`` из ответа API."""
    return [event for event in events(items) if event.get("registered") is True]


def event_rows(
    items: Any,
    tz: str,
    origin: str,
    *,
    only_registered: bool = False,
) -> list[list[InlineKeyboardButton]]:
    """Ряды кнопок-игр: одна кнопка на событие, id и origin — в callback_data."""
    chosen = registered_events(items) if only_registered else events(items)
    rows: list[list[InlineKeyboardButton]] = []
    for event in chosen:
        event_id = event.get("id")
        if not isinstance(event_id, int):
            continue
        registered = event.get("registered") is True
        rows.append(
            [
                InlineKeyboardButton(
                    text=event_button_label(event, tz, registered=registered),
                    callback_data=f"game:{event_id}:{origin}",
                )
            ]
        )
    return rows
