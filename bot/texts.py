"""Тексты и мелкие правила ввода для бота (без Telegram-специфики)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
KIND_LABELS = {"tournament": "турнир", "game_day": "игровой день"}
FORMAT_LABELS = {"sport": "спорт", "semisport": "полу-спорт", "city": "город"}

NICK_RE = re.compile(r"^@?[A-Za-zА-Яа-яЁё0-9_.-]{2,32}$")

GREETING = (
    "Привет! Это бот клуба: здесь можно записаться на игру и привести гостя. "
    "Откройте анонс и нажмите «Записаться»."
)
BAD_DEEP_LINK = "Не понял ссылку. Откройте анонс клуба и нажмите «Записаться»."
EVENT_NOT_FOUND = "Не нашёл такое событие. Возможно, ссылка устарела."
API_UNAVAILABLE = "Сервис записи сейчас недоступен. Попробуйте через минуту."
ALREADY_REGISTERED = "Вы уже записаны{seat}."
ASK_NAME = "Как вас записать? Пришлите игровой ник или имя"
NICK_TAKEN = "Этот ник уже занят. Пришлите другой игровой ник или имя."
REGISTER_FAILED = "Не получилось записать. Пришлите ник или имя ещё раз."
GUEST_EMPTY = "Гость без имени не создаётся. Пришлите имя гостя или /skip."
GUEST_FAILED = "Не получилось записать гостя. Пришлите имя ещё раз или /skip."
SKIP_DONE = "Хорошо, больше никого не добавляю."
CANCEL_ASK_EVENT = (
    "Не понял, какую запись отменить. Откройте анонс заново или пришлите /cancel e_<id>."
)
CANCEL_DONE = "Запись отменена."
CANCEL_NOTHING = "Активной записи не нашлось — отменять нечего."
CANCEL_FAILED = "Не получилось отменить запись. Попробуйте позже."


def parse_datetime(value: Any) -> datetime | None:
    """Разбирает ISO-дату из API; None для пустого/битого значения."""
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def fmt_when(value: Any, tz: str) -> str:
    """«07.12.2026, вс, 19:00» в часовом поясе площадки."""
    moment = parse_datetime(value)
    if moment is None:
        return "время уточняется"
    try:
        zone = ZoneInfo(tz)
    except Exception:
        zone = UTC
    local = moment.astimezone(zone)
    return f"{local:%d.%m.%Y}, {WEEKDAYS[local.weekday()]}, {local:%H:%M}"


def event_text(event: dict[str, Any], tz: str) -> str:
    """Карточка события для лички: дата, формат, место, ведущий."""
    title = str(event.get("title") or "Игра")
    kind = KIND_LABELS.get(str(event.get("kind")), str(event.get("kind") or ""))
    event_format = FORMAT_LABELS.get(str(event.get("format")), str(event.get("format") or ""))
    lines = [f"🎭 {title}", f"📅 {fmt_when(event.get('starts_at'), tz)}"]
    if kind or event_format:
        lines.append("🎯 " + " · ".join(part for part in (kind, event_format) if part))
    if event.get("venue"):
        lines.append(f"📍 {event['venue']}")
    if event.get("host_name"):
        lines.append(f"🎙 Ведущий: {event['host_name']}")
    capacity = event.get("capacity")
    if capacity:
        lines.append(f"🪑 Мест: {capacity}")
    return "\n".join(lines)


def display_user_name(user: Any) -> str:
    """Имя из профиля Telegram для первичной регистрации."""
    first = str(getattr(user, "first_name", "") or "").strip()
    last = str(getattr(user, "last_name", "") or "").strip()
    name = " ".join(part for part in (first, last) if part)
    if not name:
        username = str(getattr(user, "username", "") or "").strip()
        name = username
    return name[:64] or "Игрок"


def looks_like_nick(text: str) -> bool:
    """Ник — одно слово без пробелов; всё остальное считаем именем."""
    candidate = text.strip()
    if not candidate or len(candidate.split()) != 1:
        return False
    if not NICK_RE.fullmatch(candidate):
        return False
    return any(char.isalpha() for char in candidate)


def seat_suffix(place: int | None) -> str:
    return f", место {place}" if place else ""
