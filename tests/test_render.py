"""Рендер поста в стиле клуба: golden на реальный анонс, столы, время, лимит."""

import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.render import (
    MAX_POST_LEN,
    Participant,
    fmt_event_date,
    fmt_event_time,
    header_lines,
    players_text,
)

FIXTURES = Path(__file__).parent / "fixtures"
MSK = ZoneInfo("Europe/Moscow")

REFERENCE_EVENT = SimpleNamespace(
    title="Игровой день",
    kind="game_day",
    format="semisport",
    starts_at=datetime(2026, 12, 5, 18, 30, tzinfo=MSK),
    ends_at=datetime(2026, 12, 5, 23, 30, tzinfo=MSK),
    venue="Клуб",
    host_name="Шахматист, Мемолог",
    capacity=None,
    tables_count=2,
    table_capacities=[12, 10],
    cta_text=None,
    notes=None,
)

TABLE_ONE = [
    "Виктория",
    "Никита",
    "Веселый",
    "Ира",
    "Димасик",
    "Евгения",
    "Драничак",
    "Мелисса",
    "Максим",
    "",  # гость +1 без имени
    "Олег",
]
TABLE_TWO = [
    "Цифра",
    "Eva",
    "Hubaxis",
    "Ёшкин Кот",
    "Alex",
    "Oljalle",
    "Шрек",
    "Фиона",
    "Алистар",
    "Экспедитор",
]


def reference_participants() -> list[Participant]:
    people: list[Participant] = []
    for name in TABLE_ONE:
        if not name:
            people.append(Participant("", "guest", "19:00", 1))
        elif name == "Мелисса":
            people.append(Participant(name, "registered", "19:30", 1))
        else:
            people.append(Participant(name, "registered", None, 1))
    for name in TABLE_TWO:
        arrival = "20:00" if name == "Экспедитор" else None
        people.append(Participant(name, "registered", arrival, 2))
    return people


def normalize(text: str) -> list[str]:
    """Сравнение «по смыслу»: без хвостовых пробелов и лишних пустых строк."""
    lines = [line.rstrip() for line in text.strip("\n").split("\n")]
    result: list[str] = []
    for line in lines:
        if line == "" and (not result or result[-1] == ""):
            continue
        result.append(line)
    return result


def test_golden_matches_club_reference() -> None:
    """Тот же состав (12 + 10 мест) даёт текст эталона с точностью до пустых строк."""
    expected = (FIXTURES / "club_style.txt").read_text(encoding="utf-8")
    text = players_text(REFERENCE_EVENT, reference_participants())
    assert normalize(text) == normalize(expected)


def test_golden_is_stable_and_fits_limit() -> None:
    text = players_text(REFERENCE_EVENT, reference_participants())
    assert len(text) <= MAX_POST_LEN
    assert text.count("1. Виктория") == 1
    assert "12." in text.split("\n\n")[1].splitlines()
    assert "Стол" not in text


def test_date_and_time_format() -> None:
    assert fmt_event_date(datetime(2026, 12, 12, 18, 30, tzinfo=MSK)) == "12.12, суббота"
    assert (
        fmt_event_time(
            datetime(2026, 12, 12, 18, 30, tzinfo=MSK),
            datetime(2026, 12, 12, 23, 30, tzinfo=MSK),
        )
        == "18:30-23:30"
    )
    assert fmt_event_time(datetime(2026, 12, 12, 18, 30, tzinfo=MSK), None) == "18:30"


def test_header_has_no_emoji_and_single_host() -> None:
    event = SimpleNamespace(
        starts_at=datetime(2026, 12, 12, 18, 30, tzinfo=MSK),
        ends_at=None,
        format="sport",
        host_name="Шахматист",
    )
    lines = header_lines(event)
    assert lines == ["12.12, суббота", "18:30", "Спорт", "Ведущий: Шахматист"]
    assert all(not re.search(r"[\U0001F300-\U0001FAFF]", line) for line in lines)


def test_guest_with_name_and_anonymous() -> None:
    event = SimpleNamespace(
        starts_at=datetime(2026, 12, 12, 18, 30, tzinfo=MSK),
        ends_at=None,
        format="city",
        host_name=None,
        capacity=5,
        tables_count=1,
        cta_text="Сбор в 18:00",
    )
    text = players_text(
        event,
        [
            Participant("Первый", "registered"),
            Participant("Маша", "guest", "19:00"),
            Participant("", "guest"),
            Participant("Аноним 1", "anonymous"),
        ],
    )
    assert "1. Первый" in text
    assert "2. +1 (Маша) 19:00" in text
    assert "3. +1" in text
    assert "4. Аноним 1" in text
    assert "5." in text.splitlines()
    assert text.endswith("Сбор в 18:00")
    assert "Городская" in text


def test_order_is_registration_not_alphabet() -> None:
    event = SimpleNamespace(
        starts_at=datetime(2026, 12, 12, 18, 30, tzinfo=MSK),
        ends_at=None,
        format="sport",
        host_name=None,
        capacity=None,
        tables_count=1,
        cta_text="x",
    )
    text = players_text(event, [Participant("Яна"), Participant("Анна")])
    lines = [line for line in text.splitlines() if re.match(r"^\d+\. ", line)]
    assert lines[0].startswith("1. Яна")
    assert lines[1].startswith("2. Анна")


def test_truncates_with_remainder_and_keeps_cta() -> None:
    event = SimpleNamespace(
        starts_at=datetime(2026, 12, 12, 18, 30, tzinfo=MSK),
        ends_at=None,
        format="sport",
        host_name=None,
        capacity=None,
        tables_count=1,
        cta_text="Кто еще?",
    )
    participants = [Participant(f"Очень длинный ник игрока номер {i}") for i in range(400)]
    text = players_text(event, participants)
    assert len(text) <= MAX_POST_LEN
    assert "…и ещё" in text
    shown = sum(1 for line in text.splitlines() if re.match(r"^\d+\. ", line))
    hidden = int(text.rsplit("…и ещё ", 1)[1].split("\n")[0])
    assert shown + hidden == 400
    assert text.endswith("Кто еще?")


def test_render_code_has_no_old_header_emoji() -> None:
    """Приёмка: в коде рендера нет эмодзи старого формата поста."""
    source = Path(__file__).parents[1].joinpath("app/render.py").read_text(encoding="utf-8")
    for emoji in ("🎭", "📅", "🎯", "📍", "🎙", "🪑"):
        assert emoji not in source
