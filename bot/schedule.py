"""Расписание ближайшей недели для лички: текст без Telegram-специфики.

Одна строка на событие — дата, день недели, время, формат и ведущие; под ней
ссылка на пост клуба (если канал известен и сообщение отправлено) и отметка
«вы записаны». Если поста ещё нет, вместо ссылки «пост готовится».
"""

from __future__ import annotations

from typing import Any

from bot.texts import FORMAT_LABELS, fmt_time, fmt_when

SCHEDULE_HEADER = "Ближайшая неделя:"
SCHEDULE_EMPTY = "На ближайшую неделю игр пока нет."
SCHEDULE_LIMIT = 10
POST_PENDING = "  пост готовится"
REGISTERED_MARK = "вы записаны"

# Анонс и список участников склеены в один пост, но если в цели их два,
# для ссылки предпочитаем пост участников (он живёт дольше и правится).
POST_KIND_ORDER = {"players": 0, "announce": 1}


def _hosts_tail(host_name: Any) -> str | None:
    """«ведущие: А, Б»; при одном ведущем — «ведущий: А»."""
    if not host_name:
        return None
    names = [part.strip() for part in str(host_name).split(",") if part.strip()]
    if not names:
        return None
    label = "ведущие" if len(names) > 1 else "ведущий"
    return f"{label}: {', '.join(names)}"


def event_line(event: dict[str, Any], tz: str) -> str:
    """«12.12, суббота 18:30-23:30 — Полуспорт, ведущие: А, Б»."""
    when = fmt_when(event.get("starts_at"), tz)
    time = fmt_time(event.get("starts_at"), event.get("ends_at"), tz)
    head = f"{when} {time}"
    event_format = FORMAT_LABELS.get(
        str(event.get("format")), str(event.get("format") or "")
    ).strip()
    hosts = _hosts_tail(event.get("host_name"))
    tail = ", ".join(part for part in (event_format, hosts) if part)
    return f"{head} — {tail}" if tail else head


def post_publication(event: dict[str, Any]) -> dict[str, Any] | None:
    """Публикация, по которой можно дать ссылку: есть username и message_id."""
    publications = event.get("publications")
    if not isinstance(publications, list):
        return None
    found: list[dict[str, Any]] = []
    for publication in publications:
        if not isinstance(publication, dict):
            continue
        username = str(publication.get("username") or "").strip().lstrip("@")
        message_id = publication.get("message_id")
        if not username or not isinstance(message_id, int):
            continue
        found.append({**publication, "username": username})
    if not found:
        return None
    found.sort(key=lambda item: POST_KIND_ORDER.get(str(item.get("kind")), 2))
    return found[0]


def post_line(event: dict[str, Any]) -> str:
    """Строка под событием: ссылка на пост с отметкой записи или «готовится»."""
    publication = post_publication(event)
    if publication is None:
        return POST_PENDING
    line = f"  https://t.me/{publication['username']}/{publication['message_id']}"
    if event.get("registered") is True:
        line = f"{line} · {REGISTERED_MARK}"
    return line


def schedule_text(items: Any, tz: str) -> str:
    """Текст расписания: шапка, до 10 событий, «…и ещё N» для остальных."""
    events: list[dict[str, Any]] = []
    if isinstance(items, list):
        events = [item for item in items if isinstance(item, dict)]
    if not events:
        return SCHEDULE_EMPTY
    shown = events[:SCHEDULE_LIMIT]
    lines = [SCHEDULE_HEADER]
    for event in shown:
        lines.append(event_line(event, tz))
        lines.append(post_line(event))
    if len(events) > SCHEDULE_LIMIT:
        lines.append(f"…и ещё {len(events) - SCHEDULE_LIMIT}")
    return "\n".join(lines)
