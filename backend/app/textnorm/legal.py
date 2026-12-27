"""Vietnamese legal document numbers (số hiệu văn bản).

``51/2001/QH10``, ``Nghị định 15/2020/NĐ-CP``, ``Thông tư 01/2021/TT-BTC``,
``Quyết định 1234/QĐ-UBND``: number, optional issuing year, then the code of the document type
and issuing body. Without this pass the slashes made them look like fractions or dates
(``năm mươi mốt/hai nghìn không trăm linh một/QH mười``).

Reading convention (one rule for every such number)::

    số <number>, năm <year>, <code spelled out>

* ``số`` is added unless the word right before is already ``số``;
* the number is a cardinal (leading zeros dropped: ``01`` → ``một``), the year a cardinal;
* the code is spelled letter by letter with the Vietnamese letter names used for acronyms
  (``QH`` → ``quy hát``, ``NĐ-CP`` → ``nờ đê xê pê``, ``TT-BTC`` → ``tê tê bê tê xê``); digit
  runs inside the code are read as numbers (``QH10`` → ``quy hát mười``); hyphens are dropped.

So ``Nghị định 15/2020/NĐ-CP`` → ``Nghị định số mười lăm, năm hai nghìn không trăm hai mươi,
nờ đê xê pê`` and ``1234/QĐ-UBND`` → ``số một nghìn hai trăm ba mươi tư, quy đê u bê nờ dê``.

Runs before the abbreviation pass (which would otherwise expand ``UBND`` inside the code) and
before dates (``1/2021`` must not become ``tháng một năm …``). A code must start with an
upper-case letter and contain at least two letters, so ``3/4``, ``1/2/2020`` and ``5/km`` are
left to the other passes.
"""

from __future__ import annotations

import re

from app.textnorm.numbers import read_integer

# Letter names for spelled-out acronyms (L, M, N, R take the "-ờ" names, as in "u bê nờ dê").
LETTER_NAMES: dict[str, str] = {
    "A": "a",
    "Ă": "á",
    "Â": "ớ",
    "B": "bê",
    "C": "xê",
    "D": "dê",
    "Đ": "đê",
    "E": "e",
    "Ê": "ê",
    "F": "ép",
    "G": "giê",
    "H": "hát",
    "I": "i",
    "J": "gi",
    "K": "ca",
    "L": "lờ",
    "M": "mờ",
    "N": "nờ",
    "O": "o",
    "Ô": "ô",
    "Ơ": "ơ",
    "P": "pê",
    "Q": "quy",
    "R": "rờ",
    "S": "ét",
    "T": "tê",
    "U": "u",
    "Ư": "ư",
    "V": "vê",
    "W": "vê kép",
    "X": "ích xì",
    "Y": "i dài",
    "Z": "dét",
}

_UPPER = "A-ZĂÂĐÊÔƠƯ"
_CODE = rf"[{_UPPER}][{_UPPER}0-9]*(?:-[{_UPPER}0-9]+)*"
_LEGAL_NUMBER = re.compile(
    rf"(?<![\w/.,-])(?P<num>\d{{1,5}})/(?:(?P<year>\d{{4}})/)?(?P<code>{_CODE})(?![\w/-])"
)
_SO_BEFORE = re.compile(r"(?i:\bsố)\s*$")
_CODE_PART = re.compile(r"\d+|.")


def spell_code(code: str) -> str:
    """``NĐ-CP`` → ``nờ đê xê pê``; ``QH10`` → ``quy hát mười``."""
    words: list[str] = []
    for part in _CODE_PART.findall(code.replace("-", "")):
        if part.isdigit():
            words.append(read_integer(int(part)))
        else:
            words.append(LETTER_NAMES.get(part) or part)
    return " ".join(words)


def _letters(code: str) -> int:
    return sum(1 for char in code if char.isalpha())


def _legal_number(match: re.Match[str]) -> str:
    code = match.group("code")
    if _letters(code) < 2:
        return match.group(0)
    parts = [read_integer(int(match.group("num")))]
    if match.group("year"):
        parts.append(f"năm {read_integer(int(match.group('year')))}")
    parts.append(spell_code(code))
    reading = ", ".join(parts)
    before = match.string[: match.start()]
    return reading if _SO_BEFORE.search(before) else f"số {reading}"


def normalize_legal_numbers(text: str) -> str:
    """Read legal document numbers (see module docstring)."""
    return _LEGAL_NUMBER.sub(_legal_number, text)
