"""Vietnamese reading of numbers, ordinals, percentages and currency.

Integer reading rules (Northern standard):

* tens: ``mười`` for 10–19, ``<digit> mươi`` from 20;
* units after ``mươi``: 1 → ``mốt``, 4 → ``tư``, 5 → ``lăm`` (``hai mươi mốt``, ``hai mươi tư``,
  ``hai mươi lăm``); after ``mười``: 5 → ``lăm`` (``mười lăm``) but 1 and 4 stay ``một``/``bốn``;
* a zero tens digit inside a hundred reads ``linh`` (``một trăm linh năm``);
* groups: ``nghìn``, ``triệu``, ``tỷ`` (``nghìn tỷ`` for 10^12 and so on); a non-leading group
  below 100 is read in full (``một nghìn không trăm linh năm``), all-zero groups are skipped
  (``một triệu không trăm linh năm`` for 1.000.005).

Number token formats (Vietnamese convention first):

* ``1.000.000`` – dot thousands separator; ``1.000,5`` – with a decimal part;
* ``12,5`` – decimal comma, read ``phẩy``; the fractional part (≤ 3 digits) is read as a number
  with its leading zeros spoken (``0,05`` → ``không phẩy không năm``), longer parts digit by digit;
* ``1,000,000`` – English thousands, accepted only with at least two groups (a single group such
  as ``1,000`` is read as a Vietnamese decimal);
* ``3.5``, ``1.2.3`` – any other dotted number is read part by part with ``chấm``
  (versions, English decimals);
* integers with a leading zero (``007``, ``0912``) or longer than 15 digits are read digit by
  digit.

Context rules applied by :func:`normalize_numbers` (in order):

1. ordinals after ``thứ`` (1 → ``nhất``, 4 → ``tư``) and after ``hạng``/``giải``
   (1 → ``nhất``, 2 → ``nhì``, 4 → ``tư``); other values are read as cardinals;
2. a hyphen or en dash between two numbers is a range: ``3-5`` → ``ba đến năm``;
3. a hyphen between a letter and a number becomes a space (``COVID-19``);
4. a leading ``-`` is a negative sign (``âm``);
5. any remaining ``a/b`` is read ``a trên b`` (dates were handled earlier by :mod:`dates`);
6. a ``:`` between digits that is not a valid time (scores, ratios) becomes a space;
7. all remaining number tokens are spelled out.

:func:`normalize_currency_percent` runs before :func:`normalize_numbers` and only rewrites
symbols into words next to the (still numeric) amount: ``50%`` → ``50 phần trăm``,
``100.000đ`` → ``100.000 đồng``, ``$5`` → ``5 đô la``.
"""

from __future__ import annotations

import re

DIGITS: tuple[str, ...] = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")

_SCALES: tuple[tuple[int, str], ...] = ((10**9, "tỷ"), (10**6, "triệu"), (10**3, "nghìn"))

_MAX_CARDINAL_DIGITS = 15


def _read_below_100(n: int) -> str:
    tens, units = divmod(n, 10)
    if tens == 0:
        return DIGITS[units]
    if tens == 1:
        if units == 0:
            return "mười"
        return "mười lăm" if units == 5 else f"mười {DIGITS[units]}"
    head = f"{DIGITS[tens]} mươi"
    if units == 0:
        return head
    tail = {1: "mốt", 4: "tư", 5: "lăm"}.get(units, DIGITS[units])
    return f"{head} {tail}"


def _read_below_1000(n: int, *, full: bool) -> str:
    """Read 0 < n < 1000; ``full`` forces the hundreds (``không trăm``) for inner groups."""
    hundreds, rest = divmod(n, 100)
    if not hundreds and not full:
        return _read_below_100(rest)
    head = f"{DIGITS[hundreds]} trăm"
    if rest == 0:
        return head
    if rest < 10:
        return f"{head} linh {DIGITS[rest]}"
    return f"{head} {_read_below_100(rest)}"


def _read_positive(n: int, *, leading: bool) -> str:
    for size, name in _SCALES:
        if n >= size:
            high, low = divmod(n, size)
            head = f"{_read_positive(high, leading=leading)} {name}"
            if low == 0:
                return head
            return f"{head} {_read_positive(low, leading=False)}"
    return _read_below_1000(n, full=not leading)


def read_integer(n: int) -> str:
    """Spell out an integer in Vietnamese: ``105`` → ``một trăm linh năm``."""
    if n < 0:
        return f"âm {read_integer(-n)}"
    if n == 0:
        return DIGITS[0]
    return _read_positive(n, leading=True)


def read_digits(digits: str) -> str:
    """Read a digit string one digit at a time: ``0912`` → ``không chín một hai``."""
    return " ".join(DIGITS[int(d)] for d in digits)


def read_int_token(token: str) -> str:
    """Read a plain digit token, falling back to digit-by-digit for codes and huge values."""
    if (len(token) > 1 and token[0] == "0") or len(token) > _MAX_CARDINAL_DIGITS:
        return read_digits(token)
    return read_integer(int(token))


def read_fraction_part(frac: str) -> str:
    """Read the part after a decimal comma: ``5`` → ``năm``, ``05`` → ``không năm``."""
    if len(frac) > 3:
        return read_digits(frac)
    stripped = frac.lstrip("0")
    words = [DIGITS[0]] * (len(frac) - len(stripped))
    if stripped:
        words.append(read_integer(int(stripped)))
    return " ".join(words)


def read_decimal(integer_part: str, frac: str) -> str:
    """Read ``integer_part,frac``: ``12``, ``5`` → ``mười hai phẩy năm``."""
    return f"{read_int_token(integer_part)} phẩy {read_fraction_part(frac)}"


def read_ordinal(n: int, keyword: str = "thứ") -> str:
    """Ordinal word used after ``thứ`` (default) or ``hạng``/``giải``."""
    table = _ORDINALS.get(keyword.lower(), _ORDINALS["thứ"])
    return table.get(n) or read_integer(n)


_ORDINALS: dict[str, dict[int, str]] = {
    "thứ": {1: "nhất", 4: "tư"},
    "hạng": {1: "nhất", 2: "nhì", 4: "tư"},
    "giải": {1: "nhất", 2: "nhì", 4: "tư"},
}

# --------------------------------------------------------------------------------------------
# Currency and percent (symbols -> words, amounts stay numeric for the number pass)
# --------------------------------------------------------------------------------------------

_NUM = r"\d+(?:[.,]\d+)*"
_SCALE_WORD = r"(?:\s+(?:nghìn|ngàn|triệu|tỷ|tỉ))?"

_CURRENCY_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"(?<![\w.,])({_NUM})%"), r"\1 phần trăm"),
    (re.compile(rf"(?<![\w.,])({_NUM})\s+%"), r"\1 phần trăm"),
    (
        re.compile(rf"(?<![\w.,])({_NUM}{_SCALE_WORD})\s*(?:VNĐ|VND|vnđ|vnd|Đ|đ)(?!\w)"),
        r"\1 đồng",
    ),
    (re.compile(rf"(?<!\w)\$\s*({_NUM}{_SCALE_WORD})"), r"\1 đô la"),
    (re.compile(rf"(?<![\w.,])({_NUM}{_SCALE_WORD})\s*\$"), r"\1 đô la"),
    (re.compile(rf"(?<![\w.,])({_NUM}{_SCALE_WORD})\s*USD(?!\w)"), r"\1 đô la Mỹ"),
    (re.compile(rf"(?<!\w)USD\s*({_NUM}{_SCALE_WORD})"), r"\1 đô la Mỹ"),
    (re.compile(rf"(?<!\w)€\s*({_NUM}{_SCALE_WORD})"), r"\1 ơ rô"),
    (re.compile(rf"(?<![\w.,])({_NUM}{_SCALE_WORD})\s*(?:€|EUR(?!\w))"), r"\1 ơ rô"),
    (re.compile(rf"(?<!\w)£\s*({_NUM}{_SCALE_WORD})"), r"\1 bảng Anh"),
    (re.compile(rf"(?<!\w)¥\s*({_NUM}{_SCALE_WORD})"), r"\1 yên"),
)


def normalize_currency_percent(text: str) -> str:
    """Rewrite percent and currency symbols next to an amount into Vietnamese words."""
    for pattern, replacement in _CURRENCY_RULES:
        text = pattern.sub(replacement, text)
    return text


# --------------------------------------------------------------------------------------------
# Numbers
# --------------------------------------------------------------------------------------------

_ORDINAL_RE = re.compile(
    r"(?<!\w)(thứ|Thứ|THỨ|hạng|Hạng|HẠNG|giải|Giải|GIẢI)\s+(\d{1,3})(?![\d\w]|[.,]\d)"
)
_RANGE_RE = re.compile(r"(?<=\d)\s*[-–]\s*(?=\d)")
_LETTER_HYPHEN_RE = re.compile(r"(?<=[^\W\d_])-(?=\d)")
_NEGATIVE_RE = re.compile(r"(?<![\w.,)])-(?=\d)")
_SLASH_RE = re.compile(r"(?<![\d/])(\d+)/(\d+)(?![\d/])")
_COLON_RE = re.compile(r"(?<=\d):(?=\d)")
_TOKEN_RE = re.compile(
    r"""
    (?<!\d)
    (?:
        (?P<th>\d{1,3}(?:\.\d{3})+)(?:,(?P<thf>\d+))?(?!\d|\.\d)   # 1.000.000 / 1.000,5
      | (?P<en>\d{1,3}(?:,\d{3}){2,})(?!\d|,\d)                      # 1,000,000
      | (?P<dot>\d+(?:\.\d+)+)                                       # 3.5 / 1.2.3
      | (?P<int>\d+)(?:,(?P<frac>\d+))?                              # 12 / 12,5
    )
    (?!\d)
    """,
    re.VERBOSE,
)


def _ordinal(match: re.Match[str]) -> str:
    keyword, value = match.group(1), int(match.group(2))
    return f"{keyword} {read_ordinal(value, keyword)}"


def _slash(match: re.Match[str]) -> str:
    return f"{read_int_token(match.group(1))} trên {read_int_token(match.group(2))}"


def _read_token(match: re.Match[str]) -> str:
    if match.group("th"):
        words = read_integer(int(match.group("th").replace(".", "")))
        if match.group("thf"):
            words = f"{words} phẩy {read_fraction_part(match.group('thf'))}"
    elif match.group("en"):
        words = read_integer(int(match.group("en").replace(",", "")))
    elif match.group("dot"):
        words = " chấm ".join(read_int_token(part) for part in match.group("dot").split("."))
    elif match.group("frac"):
        words = read_decimal(match.group("int"), match.group("frac"))
    else:
        words = read_int_token(match.group("int"))
    text = match.string
    before = text[match.start() - 1] if match.start() > 0 else " "
    after = text[match.end()] if match.end() < len(text) else " "
    if before.isalpha():
        words = " " + words
    if after.isalpha():
        words = words + " "
    return words


def normalize_numbers(text: str) -> str:
    """Spell out every number left in ``text`` (see module docstring for the rule order)."""
    text = _ORDINAL_RE.sub(_ordinal, text)
    text = _RANGE_RE.sub(" đến ", text)
    text = _LETTER_HYPHEN_RE.sub(" ", text)
    text = _NEGATIVE_RE.sub("âm ", text)
    text = _SLASH_RE.sub(_slash, text)
    text = _COLON_RE.sub(" ", text)
    return _TOKEN_RE.sub(_read_token, text)
