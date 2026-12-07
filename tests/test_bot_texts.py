"""Тесты текстов и эвристик бота (без сети)."""

from bot.texts import (
    confirmation_text,
    event_button_label,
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
        "Игровой день",
        "12.12, суббота",
        "18:30-23:30",
        "Полуспорт",
        "Клуб на Тестовой",
        "Ведущие: Шахматист, Мемолог",
    ]
    assert "🎭" not in text and "📅" not in text


def test_event_text_skips_empty_venue_and_hosts() -> None:
    text = event_text(
        {
            "title": "",
            "format": "city",
            "starts_at": "2026-12-12T18:30:00+03:00",
            "ends_at": None,
            "venue": None,
            "host_name": None,
        },
        "Europe/Moscow",
    )
    assert text.splitlines() == ["12.12, суббота", "18:30", "Городская"]


def test_event_button_label_matches_club_format() -> None:
    assert (
        event_button_label(
            {
                "format": "semisport",
                "starts_at": "2026-12-12T18:30:00+03:00",
                "ends_at": None,
                "venue": "Аранская, зал 2",
            },
            "Europe/Moscow",
        )
        == "12.12, сб · 18:30 · Полуспорт · Аранская"
    )


def test_event_button_label_has_check_mark_for_registered() -> None:
    label = event_button_label(
        {
            "format": "sport",
            "starts_at": "2026-12-12T18:30:00+03:00",
            "ends_at": "2026-12-12T23:30:00+03:00",
            "venue": "Аранская",
        },
        "Europe/Moscow",
        registered=True,
    )
    assert label == "✅ 12.12, сб · 18:30-23:30 · Спорт · Аранская"


def test_event_button_label_omits_empty_parts() -> None:
    assert (
        event_button_label(
            {"format": None, "starts_at": "2026-12-12T18:30:00+03:00", "venue": None},
            "Europe/Moscow",
        )
        == "12.12, сб · 18:30"
    )


def test_event_button_label_without_date_says_unknown() -> None:
    assert event_button_label({"format": "sport"}, "Europe/Moscow") == (
        "Дата уточняется · Спорт"
    )


def test_event_button_label_truncates_long_venue_and_whole_text() -> None:
    label = event_button_label(
        {
            "format": "semisport",
            "starts_at": "2026-12-12T18:30:00+03:00",
            "ends_at": "2026-12-12T23:30:00+03:00",
            "venue": "Очень длинное название площадки, корпус 2",
        },
        "Europe/Moscow",
        registered=True,
    )
    assert "Очень длинное назв" in label
    assert "корпус" not in label
    assert len(label) <= 64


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
        "Если планы изменятся, откройте карточку игры и нажмите «Отменить запись»."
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
        "Вы записаны: 12.12, суббота 18:30-23:30. "
        "Если планы изменятся, откройте карточку игры и нажмите «Отменить запись»."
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
        "Вы записаны: 12.12, суббота 18:30, Клуб. "
        "Если планы изменятся, откройте карточку игры и нажмите «Отменить запись»."
    )

