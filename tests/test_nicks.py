"""Канонизация ников: один slug на визуально одинаковые написания."""

import pytest

from app.nicks import clean_nick, nick_slug


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ира", "ira"),
        ("ИРА", "ira"),
        ("ira", "ira"),
        ("IRA", "ira"),
        ("Драничак", "dranichak"),
        ("Drani4ak", "dranichak"),
        ("Соня", "sonya"),
        ("SONYA", "sonya"),
        ("  И-р_а. ", "ira"),
        ("Макс", "maks"),
        ("Maкс", "maks"),
        ("Лёша", "lesha"),
        ("Соловей", "solovei"),
    ],
)
def test_nick_slug_canonical(raw: str, expected: str) -> None:
    assert nick_slug(raw) == expected


def test_nick_slug_ignores_case_and_separators() -> None:
    assert nick_slug("Дон  Карло") == nick_slug("дон-карло") == "donkarlo"


def test_nick_slug_empty_for_garbage() -> None:
    assert nick_slug("!!! ???") == ""


def test_clean_nick_trims_and_limits() -> None:
    assert clean_nick("  Ира   Иванова ") == "Ира Иванова"
    assert len(clean_nick("я" * 200)) == 64
