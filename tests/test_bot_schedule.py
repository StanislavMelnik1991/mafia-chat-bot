"""Рендер расписания в личке: 0/1/3 событий, ссылки и отметка записи."""

from typing import Any

from bot.schedule import (
    REGISTERED_MARK,
    SCHEDULE_EMPTY,
    event_line,
    post_line,
    schedule_text,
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
        "venue": "Клуб на Тестовой",
        "host_name": "А, Б",
        "status": "published",
        "registered": False,
        "publications": [],
    }
    payload.update(overrides)
    return payload


def publication(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "target_id": 22,
        "kind": "players",
        "message_id": 8,
        "thread_id": None,
        "username": "drani4ak_test_chennel",
    }
    payload.update(overrides)
    return payload


def test_empty_schedule_has_its_own_phrase() -> None:
    assert schedule_text([], TZ) == "На ближайшую неделю игр пока нет."
    assert schedule_text(None, TZ) == SCHEDULE_EMPTY


def test_single_event_line_and_pending_post() -> None:
    text = schedule_text([event()], TZ)
    assert text.splitlines() == [
        "Ближайшая неделя:",
        "12.12, суббота 18:30-23:30 — Полуспорт, ведущие: А, Б",
        "  пост готовится",
    ]


def test_single_host_is_singular() -> None:
    assert (
        event_line(event(host_name="А"), TZ)
        == "12.12, суббота 18:30-23:30 — Полуспорт, ведущий: А"
    )
    assert event_line(event(host_name=None), TZ) == (
        "12.12, суббота 18:30-23:30 — Полуспорт"
    )


def test_three_events_render_in_api_order() -> None:
    items = [
        event(),
        event(
            id=2,
            format="sport",
            starts_at="2026-12-13T12:00:00+03:00",
            ends_at="2026-12-13T16:00:00+03:00",
            host_name="Шахматист",
        ),
        event(
            id=3,
            format="city",
            starts_at="2026-12-14T19:00:00+03:00",
            ends_at=None,
            host_name=None,
        ),
    ]
    assert schedule_text(items, TZ).splitlines() == [
        "Ближайшая неделя:",
        "12.12, суббота 18:30-23:30 — Полуспорт, ведущие: А, Б",
        "  пост готовится",
        "13.12, воскресенье 12:00-16:00 — Спорт, ведущий: Шахматист",
        "  пост готовится",
        "14.12, понедельник 19:00 — Городская",
        "  пост готовится",
    ]


def test_link_and_registered_mark() -> None:
    item = event(registered=True, publications=[publication()])
    assert schedule_text([item], TZ).splitlines() == [
        "Ближайшая неделя:",
        "12.12, суббота 18:30-23:30 — Полуспорт, ведущие: А, Б",
        "  https://t.me/drani4ak_test_chennel/8 · " + REGISTERED_MARK,
    ]


def test_link_without_registration_has_no_mark() -> None:
    assert post_line(event(publications=[publication()])) == (
        "  https://t.me/drani4ak_test_chennel/8"
    )


def test_username_is_cleaned_of_at_sign() -> None:
    assert post_line(event(publications=[publication(username="@club_channel")])) == (
        "  https://t.me/club_channel/8"
    )


def test_missing_message_id_means_post_is_pending() -> None:
    assert post_line(event(publications=[publication(message_id=None)])) == (
        "  пост готовится"
    )
    assert post_line(event(publications=[publication(username=None)])) == (
        "  пост готовится"
    )


def test_players_post_preferred_over_announce() -> None:
    item = event(
        publications=[
            publication(kind="announce", message_id=5),
            publication(kind="players", message_id=8),
        ]
    )
    assert post_line(item) == "  https://t.me/drani4ak_test_chennel/8"


def test_more_than_ten_events_are_clipped() -> None:
    items = [
        event(
            id=index,
            starts_at=f"2026-12-{index + 1:02d}T18:30:00+03:00",
            ends_at=f"2026-12-{index + 1:02d}T23:30:00+03:00",
        )
        for index in range(12)
    ]
    lines = schedule_text(items, TZ).splitlines()
    assert lines[0] == "Ближайшая неделя:"
    assert lines[-1] == "…и ещё 2"
    # До 10 событий по две строки плюс шапка и хвост.
    assert len(lines) == 1 + 10 * 2 + 1
    assert lines.count("  пост готовится") == 10
