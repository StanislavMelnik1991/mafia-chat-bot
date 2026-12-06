"""Тесты текстов и эвристик бота (без сети)."""

from bot.texts import (
    confirmation_text,
    event_text,
    fmt_time,
    fmt_when,
    hosts_line,
    looks_like_nick,
)


def test_fmt_when_is_club_style() -> None:
    assert fmt_when("2026-12-12T18:30:00+03:00", "Europe/Moscow") == "12.12, суббота"


def test_fmt_time_range() -> None:
    assert (
        fmt_time(
            "2026-12-12T18:30:00+03:00", "2026-12-12T23:30:00+03:00", "Europe/Moscow"
        )
        == "18:30-23:30"
    )
    assert fmt_time("2026-12-12T18:30:00+03:00", None, "Europe/Moscow") == "18:30"


def test_fmt_when_tolerates_broken_value() -> None:
    assert fmt_when(None, "Europe/Minsk") == "время уточняется"
    assert fmt_when("not-a-date", "Europe/Minsk") == "время уточняется"


def test_event_text_has_club_header() -> None:
    text = event_text(
        {
            "title": "Игровой день",
            "kind": "game_day",
            "format": "semisport",
            "starts_at": "2026-12-12T18:30:00+03:00",
            "ends_at": "2026-12-12T23:30:00+03:00",
            "venue": "Клуб на Тестовой",
            "host_name": "Шахматист, Мемолог",
        },
        "Europe/Moscow",
    )
    assert text.splitlines() == [
        "12.12, суббота",
        "18:30-23:30",
        "Полуспорт",
        "Ведущие: Шахматист, Мемолог",
    ]
    assert "🎭" not in text and "📅" not in text


def test_hosts_line_singular_and_plural() -> None:
    assert hosts_line("Шахматист") == "Ведущий: Шахматист"
    assert hosts_line("Шахматист, Мемолог") == "Ведущие: Шахматист, Мемолог"
    assert hosts_line(None) is None


def test_nick_heuristic() -> None:
    assert looks_like_nick("Волк")
    assert looks_like_nick("@mafia_wolf")
    assert not looks_like_nick("Иван Петров")
    assert not looks_like_nick("   ")
    assert not looks_like_nick("12345")


def test_confirmation_with_venue_and_time_range() -> None:
    text = confirmation_text(
        {
            "starts_at": "2026-12-12T18:30:00+03:00",
            "ends_at": "2026-12-12T23:30:00+03:00",
            "venue": "Клуб на Тестовой",
        },
        "Europe/Moscow",
    )
    assert text == (
        "Вы записаны: 12.12, суббота 18:30-23:30, Клуб на Тестовой. "
        "Если планы изменятся — /cancel."
    )


def test_confirmation_without_venue() -> None:
    text = confirmation_text(
        {
            "starts_at": "2026-12-12T18:30:00+03:00",
            "ends_at": "2026-12-12T23:30:00+03:00",
            "venue": None,
        },
        "Europe/Moscow",
    )
    assert text == (
        "Вы записаны: 12.12, суббота 18:30-23:30. Если планы изменятся — /cancel."
    )
    assert confirmation_text(
        {
            "starts_at": "2026-12-12T18:30:00+03:00",
            "ends_at": "2026-12-12T23:30:00+03:00",
            "venue": "   ",
        },
        "Europe/Moscow",
    ) == text


def test_confirmation_without_ends_at_has_only_start() -> None:
    text = confirmation_text(
        {"starts_at": "2026-12-12T18:30:00+03:00", "ends_at": None, "venue": "Клуб"},
        "Europe/Moscow",
    )
    assert text == (
        "Вы записаны: 12.12, суббота 18:30, Клуб. Если планы изменятся — /cancel."
    )

