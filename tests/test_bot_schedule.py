"""Кнопки-игры расписания: подписи, отметка записи и фильтр «Моих записей»."""

from typing import Any

from bot.schedule import (
    REGS_EMPTY,
    REGS_TITLE,
    SCHEDULE_EMPTY,
    SCHEDULE_TITLE,
    event_rows,
    events,
    registered_events,
)

TZ = "Europe/Moscow"


def event(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": 1,
        "title": "Игровой день",
        "kind": "game_day",
        "format": "semisport",
        "starts_at": "2026-12-12T18:30:00+03:00",
        "ends_at": "2026-12-12T23:30:00+03:00",
        "venue": "Аранская, зал 2",
        "host_name": "А, Б",
        "status": "published",
        "registered": False,
        "publications": [],
    }
    payload.update(overrides)
    return payload


def texts(rows: list[list[Any]]) -> list[str]:
    return [button.text for row in rows for button in row]


def datas(rows: list[list[Any]]) -> list[str]:
    return [button.callback_data for row in rows for button in row]


def test_empty_screen_phrases_are_stable() -> None:
    assert SCHEDULE_EMPTY == "На ближайшую неделю игр пока нет."
    assert SCHEDULE_TITLE == "Ближайшие игры:"
    assert REGS_EMPTY == "Вы пока никуда не записаны."
    assert REGS_TITLE == "Мои записи:"


def test_garbage_items_are_ignored() -> None:
    assert events(None) == []
    assert events("nope") == []
    assert events([{"id": 1}, "мусор", None]) == [{"id": 1}]


def test_rows_follow_api_order_and_carry_origin() -> None:
    items = [
        event(),
        event(
            id=2,
            format="sport",
            starts_at="2026-12-13T12:00:00+03:00",
            ends_at="2026-12-13T16:00:00+03:00",
        ),
        event(
            id=3,
            format="city",
            starts_at="2026-12-14T19:00:00+03:00",
            ends_at=None,
            venue=None,
        ),
    ]
    rows = event_rows(items, TZ, "s")
    assert texts(rows) == [
        "12.12, сб · 18:30-23:30 · Полуспорт · Аранская",
        "13.12, вс · 12:00-16:00 · Спорт · Аранская",
        "14.12, пн · 19:00 · Городская",
    ]
    assert datas(rows) == ["game:1:s", "game:2:s", "game:3:s"]


def test_registered_game_has_check_mark_and_other_origin() -> None:
    rows = event_rows([event(registered=True)], TZ, "r")
    assert texts(rows) == ["✅ 12.12, сб · 18:30-23:30 · Полуспорт · Аранская"]
    assert datas(rows) == ["game:1:r"]


def test_only_registered_events_are_chosen_for_regs() -> None:
    items = [event(id=1, registered=True), event(id=2), event(id=3, registered=True)]
    assert [item["id"] for item in registered_events(items)] == [1, 3]
    rows = event_rows(items, TZ, "r", only_registered=True)
    assert [row[0].text for row in rows] == [
        "✅ 12.12, сб · 18:30-23:30 · Полуспорт · Аранская",
        "✅ 12.12, сб · 18:30-23:30 · Полуспорт · Аранская",
    ]
    assert datas(rows) == ["game:1:r", "game:3:r"]


def test_event_without_id_is_skipped() -> None:
    rows = event_rows([{"title": "без id", "starts_at": None}], TZ, "s")
    assert rows == []
