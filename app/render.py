"""Рендер текстов постов на сервере.

Telegram-специфики здесь нет: только текст и его длина. Лимит сообщения — 4000
символов (с запасом к 4096), при переполнении список сворачивается в «…и ещё N».
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any
from zoneinfo import ZoneInfo

from app.config import settings

MAX_POST_LEN = 4000
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
FORMAT_TITLES = {"sport": "спорт", "semisport": "полу-спорт", "city": "город"}
KIND_TITLES = {"tournament": "турнир", "game_day": "игровой день"}


@dataclass(frozen=True)
class Participant:
    """Участник в том виде, в каком он попадает в текст поста."""

    display_name: str
    kind: str = "registered"


def event_tz() -> ZoneInfo:
    """Часовой пояс площадки (по умолчанию Москва)."""
    return ZoneInfo(settings.site_tz)


def fmt_datetime(value: datetime) -> str:
    """«06.12.2026, сб, 19:00» в часовом поясе площадки."""
    local = value.astimezone(event_tz())
    return f"{local:%d.%m.%Y}, {WEEKDAYS[local.weekday()]}, {local:%H:%M}"


def _clip(text: str, limit: int = MAX_POST_LEN) -> str:
    """Жёстко укладывает текст в лимит, обрезая по границе слова."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip() + "…"


def announce_text(event: Any) -> str:
    """Анонс события: дата, формат, место, ведущий, места."""
    lines = [f"🎭 {event.title}", ""]
    lines.append(f"📅 {fmt_datetime(event.starts_at)}")
    kind = KIND_TITLES.get(event.kind, event.kind)
    event_format = FORMAT_TITLES.get(event.format, event.format)
    lines.append(f"🎯 {kind} · {event_format}")
    if event.venue:
        lines.append(f"📍 {event.venue}")
    if event.host_name:
        lines.append(f"🎙 Ведущий: {event.host_name}")
    if event.capacity:
        lines.append(f"🪑 Мест: {event.capacity}")
    if event.notes:
        lines.extend(["", str(event.notes)])
    return _clip("\n".join(lines))


def players_text(event: Any, participants: Sequence[Participant]) -> str:
    """Список участников: зарегистрированные, гости, анонимы — в порядке прихода."""
    count = len(participants)
    header = f"👥 {event.title} — участники ({count})"
    if not participants:
        return header + "\n\nПока никто не записался."
    lines = [f"{i}. {p.display_name}" for i, p in enumerate(participants, start=1)]
    prefix = header + "\n\n"
    full = prefix + "\n".join(lines)
    if len(full) <= MAX_POST_LEN:
        return full
    for keep in range(len(lines) - 1, 0, -1):
        candidate = prefix + "\n".join(lines[:keep]) + f"\n…и ещё {len(lines) - keep}"
        if len(candidate) <= MAX_POST_LEN:
            return candidate
    return (prefix + f"…и ещё {len(lines)}")[:MAX_POST_LEN]


def render_hash(text: str) -> str:
    """Отпечаток отрендеренного текста: по нему видно, что пост не изменился."""
    return sha256(text.encode("utf-8")).hexdigest()
