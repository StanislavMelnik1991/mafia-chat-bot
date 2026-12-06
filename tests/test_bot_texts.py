"""Тесты текстов и эвристик бота (без сети)."""

from bot.texts import event_text, fmt_when, looks_like_nick


def test_fmt_when_converts_to_app_tz() -> None:
    assert fmt_when("2026-12-07T19:00:00+03:00", "Europe/Minsk") == "07.12.2026, пн, 19:00"


def test_fmt_when_tolerates_broken_value() -> None:
    assert fmt_when(None, "Europe/Minsk") == "время уточняется"
    assert fmt_when("not-a-date", "Europe/Minsk") == "время уточняется"


def test_event_text_has_required_fields() -> None:
    text = event_text(
        {
            "title": "Игровой день",
            "kind": "game_day",
            "format": "sport",
            "starts_at": "2026-12-07T19:00:00+03:00",
            "venue": "Клуб на Тестовой",
            "host_name": "Ведущий",
        },
        "Europe/Minsk",
    )
    assert "Игровой день" in text
    assert "07.12.2026, пн, 19:00" in text
    assert "игровой день" in text and "спорт" in text
    assert "Клуб на Тестовой" in text
    assert "Ведущий" in text


def test_nick_heuristic() -> None:
    assert looks_like_nick("Волк")
    assert looks_like_nick("@mafia_wolf")
    assert not looks_like_nick("Иван Петров")
    assert not looks_like_nick("   ")
    assert not looks_like_nick("12345")
