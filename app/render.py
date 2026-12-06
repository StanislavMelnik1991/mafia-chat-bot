"""Рендер текста поста в стиле реальных анонсов клуба.

Один пост на событие: шапка (дата, время, формат, ведущие), затем нумерованные
списки столов, затем призыв. Telegram-специфики здесь нет: только текст и его
длина. Лимит — 4000 символов, при переполнении хвост списка сворачивается в
«…и ещё N».
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any
from zoneinfo import ZoneInfo

from app.config import settings

MAX_POST_LEN = 4000

WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)
# Формат — одним словом с заглавной буквы, без точки.
FORMAT_TITLES = {"sport": "Спорт", "semisport": "Полуспорт", "city": "Городская"}
DEFAULT_CTA = (
    "Кто еще на игры в субботу?) Для записи + в чат или мне в ЛС 🥰"
)
GUEST_LABEL = "+1"


@dataclass(frozen=True)
class Participant:
    """Участник в том виде, в каком он попадает в текст поста.

    ``display_name`` — ник игрока, подпись анонима или явное имя гостя (у гостя
    без имени пустая строка: в посте он показывается как ``+1``).
    """

    display_name: str
    kind: str = "registered"
    arrival_time: str | None = None
    table_no: int = 1


def event_tz() -> ZoneInfo:
    """Часовой пояс площадки (по умолчанию Москва)."""
    return ZoneInfo(settings.site_tz)


def _local(value: datetime) -> datetime:
    return value.astimezone(event_tz())


def fmt_event_date(value: datetime) -> str:
    """«12.12, суббота» — без года, день недели строчными."""
    local = _local(value)
    return f"{local:%d.%m}, {WEEKDAYS[local.weekday()]}"


def fmt_event_time(starts_at: datetime, ends_at: datetime | None) -> str:
    """«18:30-23:30»; без конца события — только начало."""
    start = _local(starts_at)
    if ends_at is None:
        return f"{start:%H:%M}"
    return f"{start:%H:%M}-{_local(ends_at):%H:%M}"


def _hosts_line(host_name: str | None) -> str | None:
    """«Ведущие: А, Б»; при одном ведущем — «Ведущий: А»."""
    if not host_name:
        return None
    names = [part.strip() for part in str(host_name).split(",") if part.strip()]
    if not names:
        return None
    label = "Ведущие" if len(names) > 1 else "Ведущий"
    return f"{label}: {', '.join(names)}"


def table_capacities(event: Any) -> list[int | None]:
    """Размер каждого стола: список из события, иначе capacity на все столы."""
    count = int(getattr(event, "tables_count", 1) or 1)
    count = max(count, 1)
    raw = getattr(event, "table_capacities", None)
    if isinstance(raw, (list, tuple)) and len(raw) == count:
        return [int(value) if value else None for value in raw]
    capacity = getattr(event, "capacity", None)
    return [int(capacity) if capacity else None] * count


def cta_text(event: Any) -> str:
    """Призыв из события; при пустом значении — клубный вариант по умолчанию."""
    value = getattr(event, "cta_text", None)
    return str(value).strip() if value else DEFAULT_CTA


def header_lines(event: Any) -> list[str]:
    """Шапка поста: дата, время, формат, ведущие — без эмодзи и служебных полей."""
    lines = [fmt_event_date(event.starts_at)]
    ends_at = getattr(event, "ends_at", None)
    lines.append(fmt_event_time(event.starts_at, ends_at))
    title = FORMAT_TITLES.get(event.format, str(event.format))
    lines.append(title)
    hosts = _hosts_line(getattr(event, "host_name", None))
    if hosts:
        lines.append(hosts)
    return lines


def _entry_line(number: int, participant: Participant) -> str:
    if participant.kind == "guest":
        name = participant.display_name.strip()
        label = f"{GUEST_LABEL} ({name})" if name else GUEST_LABEL
    else:
        label = participant.display_name.strip() or "Аноним"
    line = f"{number}. {label}"
    if participant.arrival_time:
        line = f"{line} {participant.arrival_time}"
    return line


def _blocks(
    entries: Sequence[Participant], capacities: Sequence[int | None], total: int
) -> list[list[str]]:
    """Нумерованные списки столов; пустые места — пустым номером, если задан capacity."""
    shown = list(entries[: len(entries)])
    result: list[list[str]] = []
    for index, capacity in enumerate(capacities, start=1):
        rows = [p for p in shown if p.table_no == index]
        block = [_entry_line(number, p) for number, p in enumerate(rows, start=1)]
        # Пустые слоты рисуем только на полном списке: при обрезке они бы врали.
        if len(entries) == total and capacity is not None:
            block.extend(f"{number}." for number in range(len(rows) + 1, int(capacity) + 1))
        if block:
            result.append(block)
    return result


def _assemble(
    header: Sequence[str],
    entries: Sequence[Participant],
    keep: int,
    capacities: Sequence[int | None],
    cta: str,
) -> str:
    total = len(entries)
    shown = list(entries[:keep])
    parts = ["\n".join(header)]
    for block in _blocks(shown, capacities, total):
        parts.append("\n".join(block))
    if keep < total:
        parts.append(f"…и ещё {total - keep}")
    parts.append(cta)
    return "\n\n".join(parts)


def _clip(text: str, limit: int = MAX_POST_LEN) -> str:
    """Последний рубеж: жёстко укладывает текст в лимит по границе слова."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip() + "…"


def players_text(event: Any, participants: Sequence[Participant]) -> str:
    """Пост события целиком: шапка, списки столов, призыв.

    ``participants`` приходят в порядке заявок; ``table_no`` задаёт стол.
    """
    capacities = table_capacities(event)
    count = len(capacities)
    entries = [
        p
        if 1 <= int(p.table_no or 1) <= count
        else Participant(p.display_name, p.kind, p.arrival_time, count)
        for p in participants
    ]
    header = header_lines(event)
    cta = cta_text(event)
    total = len(entries)
    for keep in range(total, -1, -1):
        text = _assemble(header, entries, keep, capacities, cta)
        if len(text) <= MAX_POST_LEN:
            return text
    return _clip(_assemble(header, entries, 0, capacities, cta))


def render_hash(text: str) -> str:
    """Отпечаток отрендеренного текста: по нему видно, что пост не изменился."""
    return sha256(text.encode("utf-8")).hexdigest()
