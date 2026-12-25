"""Vietnamese reading of dates and times.

Handled formats (day 1–31, month 1–12, hour 0–24, minute/second 0–59; anything out of range
is left for the number pass):

* ``15/8/2024``, ``15-8-2024``, ``15.08.2024`` → ``ngày mười lăm tháng tám năm hai nghìn …``;
  a two-digit year is accepted with ``/`` or ``-`` (``21-2-39`` → ``ngày hai mươi mốt tháng hai
  năm ba mươi chín``), never with ``.`` (``1.2.10`` stays a version/section number);
* ISO ``2024-08-15`` → same reading;
* ``8/2024``, ``tháng 9/1945`` → ``tháng chín năm một nghìn chín trăm bốn mươi lăm``;
* ``2/9``, ``ngày 2/9``, ``sáng 2/9`` → ``ngày hai tháng chín`` (``sáng ngày hai tháng chín``);
* ``tháng 4`` → ``tháng tư`` (month 4 is always ``tư``);
* times ``14:30``, ``14:30:15``, ``14h30``, ``7h`` → ``mười bốn giờ ba mươi phút``, ``bảy giờ``.

When a date is preceded by ``ngày``/``mùng``/``mồng``/``hôm`` that word is kept and ``ngày`` is
not repeated; after ``sáng``/``trưa``/``chiều``/``tối``/``đêm`` the word ``ngày`` is inserted.
A bare ``d/m`` that is a valid date is read as a date: ``1/2`` therefore reads
``ngày một tháng hai``; add a lexicon entry when a fraction is meant.
Years are read as plain integers by the number pass (``năm 2024``).
"""

from __future__ import annotations

import re

from app.textnorm.numbers import read_int_token, read_integer

_KEEP_PREFIXES = frozenset({"ngày", "mùng", "mồng", "hôm"})
_PREFIX = r"(?:(?<!\w)(?P<pre>(?i:ngày|mùng|mồng|hôm|sáng|trưa|chiều|tối|đêm))\s+)?(?<![\w/.,-])"
_END = r"(?![\w/]|[.,-]\d)"

_FULL_DATE = re.compile(
    _PREFIX
    + r"(?P<d>\d{1,2})(?:(?P<sep>[/.-])(?P<m>\d{1,2})(?P=sep)(?P<y>\d{4})"
    + r"|(?P<sep2>[/-])(?P<m2>\d{1,2})(?P=sep2)(?P<y2>\d{2}))"
    + _END
)
_ISO_DATE = re.compile(_PREFIX + r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})" + _END)
_MONTH_YEAR = re.compile(
    r"(?:(?<!\w)(?P<pre>(?i:tháng))\s+)?(?<![\w/.,-])(?P<m>\d{1,2})/(?P<y>\d{4})" + _END
)
_DAY_MONTH = re.compile(_PREFIX + r"(?P<d>\d{1,2})/(?P<m>\d{1,2})" + _END)
_MONTH_WORD = re.compile(r"(?<!\w)(?P<pre>(?i:tháng))\s+(?P<m>\d{1,2})" + _END)

_TIME_COLON = re.compile(
    r"(?<![\w:.,])(?P<h>\d{1,2}):(?P<min>\d{2})(?::(?P<s>\d{2}))?(?![\w:]|[.,]\d)"
)
_TIME_H = re.compile(r"(?<![\w.,])(?P<h>\d{1,2})[hH](?P<min>\d{2})?(?!\w)")


def read_month(month: int) -> str:
    """Month number as spoken after ``tháng``: 4 → ``tư``, others as cardinals."""
    return "tư" if month == 4 else read_integer(month)


def _valid_day_month(day: int, month: int) -> bool:
    return 1 <= day <= 31 and 1 <= month <= 12


def _with_prefix(match: re.Match[str], body: str) -> str:
    """Prefix ``body`` (which starts after the word ``ngày``) with the right lead-in."""
    pre = match.group("pre")
    if pre is None:
        return f"ngày {body}"
    if pre.lower() in _KEEP_PREFIXES:
        return f"{pre} {body}"
    return f"{pre} ngày {body}"


def _full_date(match: re.Match[str]) -> str:
    groups = match.groupdict()
    month_text = groups.get("m") or groups["m2"]
    year = groups.get("y") or groups["y2"]
    day, month = int(match.group("d")), int(month_text)
    if not _valid_day_month(day, month):
        return match.group(0)
    body = f"{read_integer(day)} tháng {read_month(month)} năm {read_int_token(year)}"
    return _with_prefix(match, body)


def _day_month(match: re.Match[str]) -> str:
    day, month = int(match.group("d")), int(match.group("m"))
    if not _valid_day_month(day, month):
        return match.group(0)
    return _with_prefix(match, f"{read_integer(day)} tháng {read_month(month)}")


def _month_year(match: re.Match[str]) -> str:
    month = int(match.group("m"))
    if not 1 <= month <= 12:
        return match.group(0)
    pre = match.group("pre") or "tháng"
    return f"{pre} {read_month(month)} năm {read_int_token(match.group('y'))}"


def _month_word(match: re.Match[str]) -> str:
    month = int(match.group("m"))
    if not 1 <= month <= 12:
        return match.group(0)
    return f"{match.group('pre')} {read_month(month)}"


def _read_time(hour: int, minute: int, second: int) -> str:
    words = f"{read_integer(hour)} giờ"
    if minute:
        words += f" {read_integer(minute)} phút"
    if second:
        words += f" {read_integer(second)} giây"
    return words


def _time(match: re.Match[str]) -> str:
    hour = int(match.group("h"))
    minute = int(match.group("min") or 0)
    second = int(match.groupdict().get("s") or 0)
    if hour > 24 or minute > 59 or second > 59:
        return match.group(0)
    return _read_time(hour, minute, second)


def normalize_dates_times(text: str) -> str:
    """Spell out dates and times in ``text``."""
    text = _FULL_DATE.sub(_full_date, text)
    text = _ISO_DATE.sub(_full_date, text)
    text = _MONTH_YEAR.sub(_month_year, text)
    text = _DAY_MONTH.sub(_day_month, text)
    text = _MONTH_WORD.sub(_month_word, text)
    text = _TIME_COLON.sub(_time, text)
    return _TIME_H.sub(_time, text)
