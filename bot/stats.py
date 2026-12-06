"""Статистика игрока в личке: периоды, текст ответа и запрос к API.

Текст без Telegram-специфики: его можно проверить тестом и сверить с макетом
из карточки. Период выбирается кнопками («7 дней», «30 дней», «Всё время») или
аргументом команды: ``/stats 30``. Баллы не выдумываются: если игроку их не
выставляли, строки про баллы в ответе нет.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.api import ApiClient, ApiError
from bot.texts import API_UNAVAILABLE

STATS_NO_GAMES = "За этот период игр нет."
STATS_NO_PROFILE = "Бот не знает вашего профиля: запишитесь на игру через анонс."
STATS_MAX_CHARS = 4000

# Ключ периода → подпись в тексте и длина окна в днях (None — всё время).
STATS_PERIODS: dict[str, tuple[str, int | None]] = {
    "7": ("7 дней", 7),
    "30": ("30 дней", 30),
    "all": ("всё время", None),
}
STATS_DEFAULT = "30"
# Аргумент команды и callback_data после «ё → е» и приведения к нижнему регистру.
STATS_ALIASES = {
    "7": "7",
    "7д": "7",
    "30": "30",
    "30д": "30",
    "0": "all",
    "all": "all",
    "все": "all",
}


def parse_period(value: str | None) -> str | None:
    """Ключ периода из аргумента команды; None — аргумента нет или он не распознан."""
    if not value:
        return None
    cleaned = value.strip().casefold().replace("ё", "е")
    return STATS_ALIASES.get(cleaned)


def period_from(key: str, now: datetime | None = None) -> str | None:
    """Начало окна в ISO для API: None — «всё время» (без параметра ``from``)."""
    _label, days = STATS_PERIODS[key]
    if days is None:
        return None
    moment = now or datetime.now(UTC)
    return (moment - timedelta(days=days)).isoformat()


def stats_keyboard() -> InlineKeyboardMarkup:
    """Кнопки периодов: «7 дней», «30 дней», «Всё время»."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="7 дней", callback_data="stats:7"),
                InlineKeyboardButton(text="30 дней", callback_data="stats:30"),
                InlineKeyboardButton(text="Всё время", callback_data="stats:all"),
            ]
        ]
    )


def _plural(count: int, one: str, few: str, many: str) -> str:
    """Русская форма слова при числе: 1 игра, 2 игры, 5 игр, 11 игр, 21 игра."""
    tail = abs(count) % 100
    if 11 <= tail <= 14:
        return many
    last = tail % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def _games_word(count: int) -> str:
    return _plural(count, "игра", "игры", "игр")


def _wins_word(count: int) -> str:
    return _plural(count, "победа", "победы", "побед")


def _percent(data: dict[str, Any], wins: int, games: int) -> int:
    """Целые проценты побед: 5 из 12 → 42 (округление половины вверх)."""
    rate = data.get("win_rate")
    if isinstance(rate, (int, float)):
        value = Decimal(str(rate))
    elif games:
        value = Decimal(wins) * 100 / Decimal(games)
    else:
        return 0
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _points(value: Any) -> str:
    """Баллы без хвостового «.0»: 1.8 → «1.8», 12.0 → «12», 14.5 → «14.5»."""
    text = f"{Decimal(str(value)):.1f}"
    return text[:-2] if text.endswith(".0") else text


def stats_text(data: dict[str, Any], label: str) -> str:
    """Текст статистики: игры, победы, роли, баллы — только по данным API."""
    games = int(data.get("games") or 0)
    if games <= 0:
        return STATS_NO_GAMES
    wins = int(data.get("wins") or 0)
    lines = [
        f"За {label}: {games} {_games_word(games)}, "
        f"{wins} {_wins_word(wins)} ({_percent(data, wins, games)}%)."
    ]

    role_parts: list[str] = []
    roles = data.get("by_role")
    if isinstance(roles, list):
        for role in roles:
            if not isinstance(role, dict):
                continue
            title = str(role.get("title") or role.get("role_slug") or "").strip()
            if not title:
                continue
            role_games = int(role.get("games") or 0)
            role_wins = int(role.get("wins") or 0)
            role_parts.append(f"{title} {role_games} ({role_wins})")
    if role_parts:
        lines.append("Роли: " + ", ".join(role_parts) + ".")

    rated = int(data.get("rated_games") or 0)
    total = data.get("total_points")
    if rated > 0:
        average = data.get("avg_skill_points")
        if isinstance(average, (int, float)):
            lines.append(
                f"С баллами: {rated} {_games_word(rated)}, "
                f"средний доп. балл {_points(average)}."
            )
        else:
            # Баллы выставили, а доп. балл — ни в одной партии: среднего нет.
            lines.append(f"С баллами: {rated} {_games_word(rated)}.")
    if isinstance(total, (int, float)) and (rated > 0 or total):
        lines.append(f"Всего баллов: {_points(total)}.")

    text = "\n".join(lines)
    if len(text) > STATS_MAX_CHARS:
        text = text[: STATS_MAX_CHARS - 1] + "…"
    return text


async def stats_answer(
    api: ApiClient, tg_id: int, key: str
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Ответ на /stats: текст и кнопки периодов (None — кнопки не нужны).

    ``tg_id`` — только из сообщения игрока: чужие профили не запрашиваются.
    """
    label, _days = STATS_PERIODS[key]
    try:
        data = await api.player_stats(tg_id, date_from=period_from(key))
    except ApiError as exc:
        if exc.status_code == 404:
            return STATS_NO_PROFILE, None
        return API_UNAVAILABLE, None
    return stats_text(data, label), stats_keyboard()
