"""Built-in Vietnamese abbreviations and measurement units.

Three kinds of rules, applied in this order by :func:`expand_abbreviations`:

1. ``ABBREVIATIONS``: plain, case-sensitive table matched with the lexicon engine
   (leftmost-longest, word-boundary aware). To extend, add a ``(written, spoken)`` pair; put
   every common spelling variant (``TP.HCM``, ``TP. HCM``, ``Tp.HCM``) as its own entry.
2. ``CONTEXT_RULES``: abbreviations that are too ambiguous alone and are only expanded before a
   number (``Q.1`` → ``quận 1``, ``P.5`` → ``phường 5``, ``tr. 25`` → ``trang 25``,
   ``QL1A`` → ``quốc lộ 1A``) plus `` & `` → `` và ``.
3. ``UNITS``: measurement units, expanded only right after a digit (``5km``, ``5 km``,
   ``50m²``, ``60 km/h``, ``30°C``) so that a lone ``m`` or ``g`` in text is never touched.

Currency and ``%`` are handled by :mod:`app.textnorm.numbers`, not here.
"""

from __future__ import annotations

import re

from app.textnorm.lexicon import Lexicon

_HCM = "thành phố Hồ Chí Minh"

ABBREVIATIONS: tuple[tuple[str, str], ...] = (
    # Places and administration
    ("TP.HCM", _HCM),
    ("TP. HCM", _HCM),
    ("Tp.HCM", _HCM),
    ("Tp. HCM", _HCM),
    ("TPHCM", _HCM),
    ("TP. Hồ Chí Minh", _HCM),
    ("TP.Hồ Chí Minh", _HCM),
    ("HCM", "Hồ Chí Minh"),
    ("TP.", "thành phố"),
    ("Tp.", "thành phố"),
    ("UBND", "ủy ban nhân dân"),
    ("HĐND", "hội đồng nhân dân"),
    ("CHXHCN", "cộng hòa xã hội chủ nghĩa"),
    ("ĐCSVN", "Đảng Cộng sản Việt Nam"),
    ("VN", "Việt Nam"),
    ("LHQ", "Liên Hợp Quốc"),
    ("TW", "trung ương"),
    ("TƯ", "trung ương"),
    # Education and titles
    ("PGS.TS.", "phó giáo sư tiến sĩ"),
    ("PGS. TS.", "phó giáo sư tiến sĩ"),
    ("GS.TS.", "giáo sư tiến sĩ"),
    ("GS. TS.", "giáo sư tiến sĩ"),
    ("TS.BS.", "tiến sĩ bác sĩ"),
    ("ThS.BS.", "thạc sĩ bác sĩ"),
    ("PGS.", "phó giáo sư"),
    ("GS.", "giáo sư"),
    ("TS.", "tiến sĩ"),
    ("ThS.", "thạc sĩ"),
    ("Ths.", "thạc sĩ"),
    ("BS.", "bác sĩ"),
    ("KS.", "kỹ sư"),
    ("ĐHQG", "đại học quốc gia"),
    ("ĐH", "đại học"),
    ("THPT", "trung học phổ thông"),
    ("THCS", "trung học cơ sở"),
    # Organisations and everyday words
    ("CLB", "câu lạc bộ"),
    ("CSGT", "cảnh sát giao thông"),
    ("BHXH", "bảo hiểm xã hội"),
    ("BHYT", "bảo hiểm y tế"),
    ("TNHH", "trách nhiệm hữu hạn"),
    ("Cty", "công ty"),
    ("CTy", "công ty"),
    ("NXB", "nhà xuất bản"),
    ("Nxb.", "nhà xuất bản"),
    ("SĐT", "số điện thoại"),
    ("TCN", "trước Công nguyên"),
    ("SCN", "sau Công nguyên"),
    ("v.v...", "vân vân"),
    ("v.v.", "vân vân"),
)

CONTEXT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<!\w)Q\.\s?(?=\d)"), "quận "),
    (re.compile(r"(?<!\w)P\.\s?(?=\d)"), "phường "),
    (re.compile(r"(?<!\w)tr\.\s?(?=\d)"), "trang "),
    (re.compile(r"(?<!\w)QL\.?\s?(?=\d)"), "quốc lộ "),
    (re.compile(r"\s&\s"), " và "),
)

UNITS: tuple[tuple[str, str], ...] = (
    ("km/h", "ki lô mét trên giờ"),
    ("m/s", "mét trên giây"),
    ("km²", "ki lô mét vuông"),
    ("km2", "ki lô mét vuông"),
    ("cm²", "xen ti mét vuông"),
    ("cm³", "xen ti mét khối"),
    ("m²", "mét vuông"),
    ("m2", "mét vuông"),
    ("m³", "mét khối"),
    ("m3", "mét khối"),
    ("km", "ki lô mét"),
    ("cm", "xen ti mét"),
    ("mm", "mi li mét"),
    ("m", "mét"),
    ("kg", "ki lô gam"),
    ("mg", "mi li gam"),
    ("g", "gam"),
    ("ml", "mi li lít"),
    ("ha", "héc ta"),
    ("kWh", "ki lô oát giờ"),
    ("kW", "ki lô oát"),
    ("MW", "mê ga oát"),
    ("GHz", "gi ga héc"),
    ("MHz", "mê ga héc"),
    ("Hz", "héc"),
    ("GB", "gi ga bai"),
    ("MB", "mê ga bai"),
    ("KB", "ki lô bai"),
    ("TB", "tê ra bai"),
    ("°C", "độ C"),
    ("°F", "độ F"),
    ("°", "độ"),
)

ABBREVIATION_LEXICON = Lexicon(ABBREVIATIONS, case_sensitive=True)

_UNIT_RE = re.compile(
    r"(?<=\d)[ ]?("
    + "|".join(re.escape(u) for u, _ in sorted(UNITS, key=lambda item: (-len(item[0]), item[0])))
    + r")(?!\w)"
)
_UNIT_WORDS: dict[str, str] = dict(UNITS)


def _unit(match: re.Match[str]) -> str:
    return " " + _UNIT_WORDS[match.group(1)]


# "v.v." / "v.v..." (etc.) always ends a phrase: before a capitalised word it also ends the
# sentence, and that full stop must survive the expansion or the TTS runs the sentences together.
_ETC_BEFORE_SENTENCE = re.compile(r"(?<!\w)v\.v\.(?:\.\.)?(?=\s+[\"'(\[]?[^\W\d_])")


def _etc(match: re.Match[str]) -> str:
    rest = match.string[match.end() :].lstrip().lstrip("\"'([")
    return "vân vân." if rest[:1].isupper() else match.group(0)


def expand_abbreviations(text: str) -> str:
    """Expand built-in abbreviations, context-only abbreviations and units."""
    text = _ETC_BEFORE_SENTENCE.sub(_etc, text)
    text = ABBREVIATION_LEXICON.apply(text)
    for pattern, replacement in CONTEXT_RULES:
        text = pattern.sub(replacement, text)
    return _UNIT_RE.sub(_unit, text)
