"""Roman numerals read in Vietnamese.

Roman numerals are converted only where they are unambiguous:

* after a structural keyword, anywhere in the text: ``Chương``, ``Phần``, ``Quyển``, ``Tập``,
  ``Hồi``, ``Bài``, ``Mục``, ``Tiết``, ``Điều``, ``Khóa``/``Khoá``, ``Kỳ``/``Kì``,
  ``Giai đoạn``, ``Đại hội``, ``Thế chiến``, ``thế kỷ``/``thế kỉ`` (case-insensitive):
  ``Chương IV`` → ``Chương bốn``, ``thế kỷ XX`` → ``thế kỷ hai mươi``;
* after ``thứ`` as an ordinal: ``thứ II`` → ``thứ hai``, ``thứ IV`` → ``thứ tư``;
* in headings only (``heading=True``): a numeral that is the whole heading or starts it and is
  followed by ``.``, ``:``, ``)`` or a dash (``IV. Kết luận`` → ``bốn. Kết luận``);
* anywhere: a text that is nothing but a numeral with optional dashes/``.:)`` around it
  (``VIII``, ``- III -``, ``II. -``), or that starts with a numeral followed by ``.–``/``.-``
  (``IV.– PHỤNG-SỰ TỔ-TÔN``). Many books set section numbers as plain paragraphs instead of
  headings, so these are read like heading numbers.

Numerals must be uppercase and valid (``IIII`` is rejected). The single letters ``C``, ``D``,
``L`` and ``M`` are never treated as numerals (``Phần C`` is a label). The English pronoun
``I`` in running text is untouched because no keyword precedes it. Regnal numbers
(``Louis XIV``) are not converted; use the lexicon for those.
"""

from __future__ import annotations

import re

from app.textnorm.numbers import read_integer, read_ordinal

_ROMAN_VALID = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}

_KEYWORDS = (
    r"chương|phần|quyển|tập|hồi|bài|mục|tiết|điều|khóa|khoá|kỳ|kì|giai\s+đoạn|đại\s+hội"
    r"|thế\s+chiến|thế\s+k[ỷỉ]"
)
_KEYWORD_RE = re.compile(rf"(?<!\w)(?P<kw>(?i:{_KEYWORDS}))\s+(?P<num>[IVXLCDM]+)(?!\w)")
_ORDINAL_RE = re.compile(r"(?<!\w)(?P<kw>(?i:thứ))\s+(?P<num>[IVXLCDM]+)(?!\w)")
_HEADING_START_RE = re.compile(r"^(?P<num>[IVXLCDM]+)(?=\s*(?:[.:)\-–]|$))")
_STANDALONE_RE = re.compile(r"^(?P<pre>[\s\-–]*)(?P<num>[IVXLCDM]+)(?P<post>[\s.:)\-–]*)$")
_SECTION_START_RE = re.compile(r"^(?P<pre>)(?P<num>[IVXLCDM]+)(?P<post>\.\s?[-–])")


def roman_to_int(numeral: str) -> int | None:
    """Value of an uppercase Roman numeral, or ``None`` if it is not a valid numeral."""
    if not numeral or not _ROMAN_VALID.fullmatch(numeral):
        return None
    total = 0
    for i, char in enumerate(numeral):
        value = _VALUES[char]
        if i + 1 < len(numeral) and _VALUES[numeral[i + 1]] > value:
            total -= value
        else:
            total += value
    return total


def _value(numeral: str) -> int | None:
    if len(numeral) == 1 and numeral in "CDLM":
        return None
    return roman_to_int(numeral)


def _keyword(match: re.Match[str]) -> str:
    value = _value(match.group("num"))
    if value is None:
        return match.group(0)
    return f"{match.group('kw')} {read_integer(value)}"


def _ordinal(match: re.Match[str]) -> str:
    value = _value(match.group("num"))
    if value is None:
        return match.group(0)
    return f"{match.group('kw')} {read_ordinal(value)}"


def _heading_start(match: re.Match[str]) -> str:
    value = _value(match.group("num"))
    return match.group(0) if value is None else read_integer(value)


def _standalone(match: re.Match[str]) -> str:
    value = _value(match.group("num"))
    if value is None:
        return match.group(0)
    return f"{match.group('pre')}{read_integer(value)}{match.group('post')}"


def normalize_roman(text: str, *, heading: bool = False) -> str:
    """Spell out Roman numerals in keyword contexts (and at the start of a heading)."""
    text = _STANDALONE_RE.sub(_standalone, text)
    text = _SECTION_START_RE.sub(_standalone, text)
    text = _KEYWORD_RE.sub(_keyword, text)
    text = _ORDINAL_RE.sub(_ordinal, text)
    if heading:
        text = _HEADING_START_RE.sub(_heading_start, text)
    return text
