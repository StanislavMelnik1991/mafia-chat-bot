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
SHORT_WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
FORMAT_LABELS = {"sport": "Спорт", "semisport": "Полуспорт", "city": "Городская"}

NICK_RE = re.compile(r"^@?[A-Za-zА-Яа-яЁё0-9_.-]{2,32}$")

GREETING = (
    "Привет! Это бот клуба: здесь можно записаться на игру и отменить запись. "
    "Гостей и время прибытия вносит администратор клуба. "
    "Выберите раздел кнопками ниже."
)
BAD_DEEP_LINK = "Не понял ссылку. Откройте анонс клуба и нажмите «Записаться»."
EVENT_NOT_FOUND = "Не нашёл такое событие. Возможно, ссылка устарела."
API_UNAVAILABLE = "Сервис записи сейчас недоступен. Попробуйте через минуту."
ALREADY_REGISTERED = "Вы уже записаны{seat}."
ASK_NAME = "Как вас записать? Пришлите игровой ник или имя"
NICK_TAKEN = "Этот ник уже занят. Пришлите другой игровой ник или имя."
REGISTER_FAILED = "Не получилось записать. Пришлите ник или имя ещё раз."
CONFIRMATION = (
    "Вы записаны: {stamp}{place}. "
    "Если планы изменятся, откройте карточку игры и нажмите «Отменить запись»."
)
CANCEL_ASK_EVENT = (
    "Не понял, какую запись отменить. Откройте «Мои записи» и выберите игру."
)
CANCEL_DONE = "Запись отменена."
CANCEL_NOTHING = "Активной записи не нашлось — отменять нечего."
CANCEL_FAILED = "Не получилось отменить запись. Попробуйте позже."

# Статус карточки игры: чем заканчивается текст после шапки события.
GAME_OPEN = "Запись открыта."
GAME_REGISTERED = "Вы записаны."
GAME_CLOSED = "Запись закрыта."
# Всплывающая подсказка, если кнопку нажали в группе и username бота неизвестен.
GROUP_ONLY_DM = "Записаться можно в личке с ботом: нажмите кнопку ещё раз или откройте /start."

# Подпись кнопки-игры: venue обрезается до 18 символов, вся кнопка — до 64.
BUTTON_VENUE_LIMIT = 18
BUTTON_TEXT_LIMIT = 64
DATE_UNKNOWN = "Дата уточняется"
REGISTERED_PREFIX = "✅ "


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


def short_when(value: Any, tz: str) -> str:
    """«12.12, сб» для подписи кнопки; пустая строка, если дата не разобрана."""
    moment = parse_datetime(value)
    if moment is None:
        return ""
    local = moment.astimezone(_zone(tz))
    return f"{local:%d.%m}, {SHORT_WEEKDAYS[local.weekday()]}"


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
    """Шапка карточки игры: название, когда, время, формат, место, ведущие.

    Пустые части опускаются: события без площадки или ведущего не оставляют
    дыр в карточке.
    """
    lines: list[str] = []
    title = str(event.get("title") or "").strip()
    if title:
        lines.append(title)
    lines.append(fmt_when(event.get("starts_at"), tz))
    lines.append(fmt_time(event.get("starts_at"), event.get("ends_at"), tz))
    event_format = FORMAT_LABELS.get(
        str(event.get("format")), str(event.get("format") or "")
    ).strip()
    if event_format:
        lines.append(event_format)
    venue = str(event.get("venue") or "").strip()
    if venue:
        lines.append(venue)
    hosts = hosts_line(event.get("host_name"))
    if hosts:
        lines.append(hosts)
    return "\n".join(lines)


def event_card_text(event: dict[str, Any], tz: str, status: str) -> str:
    """Карточка игры: шапка события и статус записи отдельным абзацем."""
    return f"{event_text(event, tz)}\n\n{status}"


def venue_short(value: Any) -> str:
    """Площадка для кнопки: первый сегмент до запятой, не длиннее 18 символов."""
    first = str(value or "").split(",")[0].strip()
    return first[:BUTTON_VENUE_LIMIT]


def event_button_label(event: dict[str, Any], tz: str, *, registered: bool = False) -> str:
    """Подпись кнопки-игры: «12.12, сб · 18:30 · Полуспорт · Аранская».

    Части склеиваются через « · », пустые опускаются. У записанного игрока
    подпись начинается с «✅ ». Длина всего текста — не больше 64 символов.
    """
    prefix = REGISTERED_PREFIX if registered else ""
    when = short_when(event.get("starts_at"), tz)
    if when:
        parts = [when, fmt_time(event.get("starts_at"), event.get("ends_at"), tz)]
    else:
        parts = [DATE_UNKNOWN]
    event_format = FORMAT_LABELS.get(
        str(event.get("format")), str(event.get("format") or "")
    ).strip()
    parts.extend(part for part in (event_format, venue_short(event.get("venue"))) if part)
    label = " · ".join(part for part in parts if part)
    limit = BUTTON_TEXT_LIMIT - len(prefix)
    if len(label) > limit:
        label = label[: limit - 1].rstrip() + "…"
    return f"{prefix}{label}"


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


def confirmation_text(event: dict[str, Any], tz: str) -> str:
    """Подтверждение записи одной фразой: дата, день недели, время, место.

    Место берётся из ``venue`` события (пусто — фраза без места), время — из
    ``starts_at``/``ends_at`` (без конца — только начало).
    """
    when = fmt_when(event.get("starts_at"), tz)
    time = fmt_time(event.get("starts_at"), event.get("ends_at"), tz)
    stamp = when if time == when else f"{when} {time}"
    venue = str(event.get("venue") or "").strip()
    place = f", {venue}" if venue else ""
    return CONFIRMATION.format(stamp=stamp, place=place)


def seat_suffix(place: int | None) -> str:
    return f", место {place}" if place else ""
