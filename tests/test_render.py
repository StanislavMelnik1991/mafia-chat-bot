"""Рендер постов: аноним, порядок, лимит длины."""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.render import MAX_POST_LEN, Participant, announce_text, players_text

EVENT = SimpleNamespace(
    title="Игровой день",
    kind="game_day",
    format="sport",
    starts_at=datetime(2026, 12, 20, 19, 0, tzinfo=UTC),
    venue="Клуб",
    host_name="Судья",
    capacity=10,
    notes=None,
)


def test_players_text_shows_anonymous() -> None:
    text = players_text(
        EVENT,
        [
            Participant("Вася", "registered"),
            Participant("Гость Пети", "guest"),
            Participant("Аноним 1", "anonymous"),
        ],
    )
    assert "Игровой день — участники (3)" in text
    assert "1. Вася" in text
    assert "2. Гость Пети" in text
    assert "3. Аноним 1" in text
    assert len(text) <= MAX_POST_LEN


def test_players_text_empty() -> None:
    text = players_text(EVENT, [])
    assert "участники (0)" in text
    assert "Пока никто не записался." in text


def test_players_text_truncates_with_remainder() -> None:
    participants = [Participant(f"Очень длинный ник игрока номер {i}") for i in range(400)]
    text = players_text(EVENT, participants)
    assert len(text) <= MAX_POST_LEN
    assert "…и ещё" in text
    shown = sum(1 for line in text.splitlines() if line[:1].isdigit())
    hidden = int(text.rsplit("…и ещё ", 1)[1])
    assert shown + hidden == 400
    assert shown > 0


def test_announce_text_contains_details() -> None:
    text = announce_text(EVENT)
    assert "Игровой день" in text
    assert "20.12.2026" in text
    assert "спорт" in text
    assert "Клуб" in text
    assert len(text) <= MAX_POST_LEN
