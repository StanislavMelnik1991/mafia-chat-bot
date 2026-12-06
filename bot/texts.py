"""Тексты и мелкие правила ввода для бота (без Telegram-специфики)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)
FORMAT_LABELS = {"sport": "Спорт", "semisport": "Полуспорт", "city": "Городская"}

NICK_RE = re.compile(r"^@?[A-Za-zА-Яа-яЁё0-9_.-]{2,32}$")
TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.](\d{2})(?!\d)")

GREETING = (
    "Привет! Это бот клуба: здесь можно записаться на игру и привести гостя. "
    "Откройте анонс и нажмите «Записаться». "
    "Расписание — /games"
)
BAD_DEEP_LINK = "Не понял ссылку. Откройте анонс клуба и нажмите «Записаться»."
EVENT_NOT_FOUND = "Не нашёл такое событие. Возможно, ссылка устарела."
API_UNAVAILABLE = "Сервис записи сейчас недоступен. Попробуйте через минуту."
ALREADY_REGISTERED = "Вы уже записаны{seat}."
ASK_NAME = "Как вас записать? Пришлите игровой ник или имя"
NICK_TAKEN = "Этот ник уже занят. Пришлите другой игровой ник или имя."
REGISTER_FAILED = "Не получилось записать. Пришлите ник или имя ещё раз."
ASK_TIME = "Во сколько будете? Пришлите время или /skip"
BAD_TIME = "Не понял время. Пришлите в формате 19:30 или /skip"
ASK_GUEST = "С вами ещё кто-то? Пришлите имя гостя или /skip"
ASK_GUEST_TIME = "Во сколько будет гость? Пришлите время или /skip"
ASK_MORE_GUESTS = "Ещё кто-то? Пришлите имя или /skip"
TIME_SAVED = "Записал время: {time}."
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


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except Exception:
        return ZoneInfo("UTC")


def fmt_when(value: Any, tz: str) -> str:
    """«12.12, суббота» в часовом поясе площадки (без года)."""
    moment = parse_datetime(value)
    if moment is None:
        return "время уточняется"
    local = moment.astimezone(_zone(tz))
    return f"{local:%d.%m}, {WEEKDAYS[local.weekday()]}"


def fmt_time(starts_at: Any, ends_at: Any, tz: str) -> str:
    """«18:30-23:30»; без конца события — только начало."""
    start = parse_datetime(starts_at)
    if start is None:
        return "время уточняется"
    local_start = start.astimezone(_zone(tz))
    end = parse_datetime(ends_at)
    if end is None:
        return f"{local_start:%H:%M}"
    return f"{local_start:%H:%M}-{end.astimezone(_zone(tz)):%H:%M}"


def hosts_line(host_name: Any) -> str | None:
    """«Ведущие: А, Б»; при одном ведущем — «Ведущий: А»."""
    if not host_name:
        return None
    names = [part.strip() for part in str(host_name).split(",") if part.strip()]
    if not names:
        return None
    label = "Ведущие" if len(names) > 1 else "Ведущий"
    return f"{label}: {', '.join(names)}"


def event_text(event: dict[str, Any], tz: str) -> str:
    """Карточка события в личке — та же шапка, что и в посте клуба."""
    lines = [
        fmt_when(event.get("starts_at"), tz),
        fmt_time(event.get("starts_at"), event.get("ends_at"), tz),
    ]
    event_format = FORMAT_LABELS.get(
        str(event.get("format")), str(event.get("format") or "")
    )
    if event_format:
        lines.append(event_format)
    hosts = hosts_line(event.get("host_name"))
    if hosts:
        lines.append(hosts)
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


def parse_arrival_time(text: str) -> str | None:
    """«19:30», «в 19.30», «приду к 20:00» → «19:30»/«20:00»; иначе None."""
    match = TIME_RE.search(text or "")
    if match is None:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    return f"{hour:02d}:{minute:02d}"


def seat_suffix(place: int | None) -> str:
    return f", место {place}" if place else ""
