"""Канонизация ников: один slug на визуально одинаковые написания.

Порядок из справочника ограничений (references/...md в скилле): NFKC + casefold,
``ё→е``, ``й→и``, гомоглифы латиница→кириллица, цифровые замены, транслитерация
кириллицы в латиницу. Результат — ``[a-z0-9]+``, он и хранится в
``players.nick_slug`` (UNIQUE).
"""

import re
import unicodedata

# Латиница, которую в никах читают как кириллицу.
_LAT_TO_CYR = {
    "a": "а",
    "b": "в",
    "c": "с",
    "e": "е",
    "h": "н",
    "i": "и",
    "k": "к",
    "m": "м",
    "o": "о",
    "p": "р",
    "t": "т",
    "u": "у",
    "x": "х",
    "j": "ј",
}

# Цифровые замены из скилла.
_DIGITS = {"4": "ч", "0": "о", "1": "и", "3": "з", "6": "б"}

_CYR_TO_LAT = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "i",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
    "ј": "j",
}

_NON_SLUG = re.compile(r"[^a-z0-9]+")
MAX_NICK_LEN = 64


def _map_homoglyphs(value: str) -> str:
    """Латиница → кириллица; ``y`` остаётся латинской перед гласной (Sonya, а не «сонуа»)."""
    result: list[str] = []
    for index, char in enumerate(value):
        if char == "y":
            following = value[index + 1] if index + 1 < len(value) else ""
            result.append("y" if following in "aeiou" else "у")
        else:
            result.append(_LAT_TO_CYR.get(char, char))
    return "".join(result)


def nick_slug(raw: str) -> str:
    """Возвращает канонический slug ника (может быть пустым для мусорного ввода)."""
    normalized = unicodedata.normalize("NFKC", raw).casefold()
    normalized = normalized.replace("ё", "е").replace("й", "и")
    normalized = _map_homoglyphs(normalized)
    normalized = "".join(_DIGITS.get(ch, ch) for ch in normalized)
    normalized = "".join(_CYR_TO_LAT.get(ch, ch) for ch in normalized)
    return _NON_SLUG.sub("", normalized)


def clean_nick(raw: str) -> str:
    """Обрезает ник до длины колонки и убирает ведущие/хвостовые пробелы."""
    return " ".join(raw.split())[:MAX_NICK_LEN]
