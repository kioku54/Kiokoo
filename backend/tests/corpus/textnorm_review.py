"""Generate ``docs/textnorm-review.md``: Vietnamese normalization quality on the real corpus.

Usage (from ``backend/``, after ``fetch.py``)::

    uv run python -I tests/corpus/textnorm_review.py

Samples ~200 segments of the Vietnamese books that contain digits, dates, abbreviations, Roman
numerals, foreign words or special punctuation, shows ``text_display`` → ``text_tts`` and flags
suspicious outputs; adds corpus-wide frequency lists (leftover symbols, foreign words,
abbreviation-like tokens) to seed the lexicon. Only the part of the document between the
``GENERATED`` markers is rewritten; the hand-written findings above it are kept.

WS Export front/back matter (the "Bìa trong" title page and the "Giới thiệu" credits page) is
left out of the review: it is the same boilerplate in every Wikisource book (contributor user
names, licence URLs) and is covered by a recommendation instead.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))

from app.textnorm.abbreviations import ABBREVIATIONS  # noqa: E402
from app.textnorm.roman import roman_to_int  # noqa: E402
from tests.corpus import corpus  # noqa: E402

OUT = BACKEND.parent / "docs" / "textnorm-review.md"
BEGIN = "<!-- BEGIN GENERATED (tests/corpus/textnorm_review.py) -->"
END = "<!-- END GENERATED -->"
BOILERPLATE_CHAPTERS = frozenset({"Bìa trong", "Giới thiệu"})

# -- detectors on the display text -----------------------------------------------------------

_DIGIT = re.compile(r"\d")
_DATE = re.compile(
    r"\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?|(?i:tháng|năm|ngày|mồng|mùng)\s+\d|\d{1,2}\s?[hH:]\d{2}"
)
_ABBR = re.compile(r"(?<!\w)[A-ZĐ]{2,}(?!\w)|(?<!\w)(?:[^\W\d_]{1,3}\.){2,}")
_BUILTIN_ABBR = re.compile(
    "|".join(
        (r"(?<!\w)" if term[0].isalnum() else "")
        + re.escape(term)
        + (r"(?!\w)" if term[-1].isalnum() else "")
        for term, _ in sorted(ABBREVIATIONS, key=lambda item: -len(item[0]))
    )
)
_ROMAN = re.compile(r"(?<!\w)[IVXLCDM]{1,7}(?!\w)")
_WORD = re.compile(r"[^\W\d_]+")
_PLAIN_PUNCT = set(".,;:!?'\"()-– ")
_SYLLABLE = re.compile(
    r"^(?:ngh|ng|nh|ch|gh|gi|kh|ph|qu|th|tr|[bcdghklmnpqrstvx])?[aeiouy]{1,3}(?:ch|ng|nh|[cmnpt])?$"
)
_RISKY_READINGS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    # (flag, pattern in display, pattern in tts)
    ("dotted-number", re.compile(r"\d\.\d"), re.compile(r"\bchấm\b")),
    ("slash", re.compile(r"\d/\d"), re.compile(r"\btrên\b|/")),
    ("range", re.compile(r"\d\s*[-–]\s*\d"), re.compile(r"\bđến\b")),
    ("negative", re.compile(r"(?<![\w.,)])-\d"), re.compile(r"\bâm\b")),
    ("currency", re.compile(r"\d\s*\$|\$\s*\d"), re.compile(r"đô la")),
)


def strip_marks(word: str) -> str:
    decomposed = unicodedata.normalize("NFD", word.lower().replace("đ", "d"))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def is_vietnamese_syllable(word: str) -> bool:
    return bool(_SYLLABLE.match(strip_marks(word)))


def is_roman(token: str) -> bool:
    return not (len(token) == 1 and token in "CDLM") and roman_to_int(token) is not None


def foreign_words(text: str) -> list[str]:
    return [
        w
        for w in _WORD.findall(text)
        if len(w) > 2  # list letters "b)", initials "Ng.", "Tr." are not foreign words
        and not is_vietnamese_syllable(w)
        and not (w.isupper() and len(w) <= 6)  # acronyms are counted as abbreviations
        and not is_roman(w)
        and not any("\u4e00" <= ch <= "\u9fff" for ch in w)  # Hán characters: own flag
    ]


def has_han(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf" for ch in text)


def leftover_symbols(tts: str) -> list[str]:
    return [ch for ch in tts if not (ch.isalpha() or ch in _PLAIN_PUNCT or ch.isspace())]


def abbreviation_tokens(text: str) -> list[str]:
    return [
        tok
        for tok in (m.group(0) for m in _ABBR.finditer(text))
        if not is_roman(tok) and not is_vietnamese_syllable(tok)
    ]


CATEGORIES: tuple[tuple[str, int, Callable[[str], bool]], ...] = (
    ("Numbers", 40, lambda d: bool(_DIGIT.search(d)) and not _DATE.search(d)),
    ("Dates and times", 30, lambda d: bool(_DATE.search(d))),
    (
        "Abbreviations",
        35,
        lambda d: bool(_BUILTIN_ABBR.search(d)) or bool(abbreviation_tokens(d)),
    ),
    (
        "Roman numerals",
        30,
        lambda d: any(
            is_roman(m.group(0)) and (len(m.group(0)) > 1 or len(d) < 8) for m in _ROMAN.finditer(d)
        ),
    ),
    ("Foreign words", 35, lambda d: bool(foreign_words(d))),
    ("Special punctuation", 30, lambda d: bool(leftover_symbols(d)) or has_han(d)),
)


# -- data ------------------------------------------------------------------------------------


@dataclass
class Item:
    book: str
    chapter: str
    kind: str
    display: str
    tts: str
    flags: list[str] = field(default_factory=list)


def flags_of(display: str, tts: str) -> list[str]:
    flags: list[str] = []
    if _DIGIT.search(tts):
        flags.append("digit left")
    symbols = sorted(set(leftover_symbols(tts)))
    if symbols:
        flags.append("symbol " + " ".join(f"`{s}`" for s in symbols))
    if has_han(tts):
        flags.append("Hán characters")
    romans = [
        m.group(0) for m in _ROMAN.finditer(tts) if len(m.group(0)) > 1 and is_roman(m.group(0))
    ]
    if romans:
        flags.append("roman " + ", ".join(sorted(set(romans))))
    foreign = foreign_words(tts)
    if foreign:
        flags.append("foreign " + ", ".join(sorted(set(foreign))[:6]))
    abbrs = abbreviation_tokens(tts)
    if abbrs:
        flags.append("abbr " + ", ".join(sorted(set(abbrs))[:6]))
    if re.search(r"https?://|www\.", display):
        flags.append("URL")
    for name, in_display, in_tts in _RISKY_READINGS:
        if in_display.search(display) and in_tts.search(tts):
            flags.append(f"check {name}")
    return flags


def collect() -> list[Item]:
    items: list[Item] = []
    for book in corpus.manifest():
        if not book.vietnamese or not book.path.exists():
            continue
        parsed = corpus.parsed(book.id).book
        if parsed is None:
            continue
        for chapter, segments in zip(
            parsed.chapters, corpus.segmented(book.id).chapters, strict=True
        ):
            if chapter.title in BOILERPLATE_CHAPTERS:
                continue
            for seg in segments:
                if seg.kind == "intro" or not seg.text_display:
                    continue
                items.append(
                    Item(
                        book=book.id,
                        chapter=chapter.title,
                        kind=seg.kind,
                        display=seg.text_display,
                        tts=seg.text_tts,
                        flags=flags_of(seg.text_display, seg.text_tts),
                    )
                )
    return items


def spread(items: list[Item], limit: int) -> list[Item]:
    """Deterministic sample: round-robin over books, evenly spaced inside each book."""
    by_book: dict[str, list[Item]] = defaultdict(list)
    for item in items:
        by_book[item.book].append(item)
    per_book = {
        book: [
            group[int(i * len(group) / min(len(group), limit))]
            for i in range(min(len(group), limit))
        ]
        for book, group in by_book.items()
    }
    out: list[Item] = []
    while len(out) < limit and any(per_book.values()):
        for book in list(per_book):
            if per_book[book] and len(out) < limit:
                out.append(per_book[book].pop(0))
    return out


# -- rendering -------------------------------------------------------------------------------


def cell(text: str, limit: int = 240) -> str:
    text = text if len(text) <= limit else text[: limit - 1] + "…"
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def table(rows: Iterable[Item], start: int) -> list[str]:
    lines = [
        "| # | book | input (`text_display`) | output (`text_tts`) | flags |",
        "|---|---|---|---|---|",
    ]
    for i, item in enumerate(rows, start):
        book = item.book.removeprefix("vi-")
        flags = "; ".join(item.flags) or "–"
        lines.append(
            f"| {i} | {book} | {cell(item.display)} | {cell(item.tts)} | {cell(flags, 160)} |"
        )
    return lines


def render(items: list[Item]) -> str:
    lines: list[str] = [BEGIN, ""]
    books = sorted({i.book for i in items})
    lines += [
        f"Generated on {date.today().isoformat()} from {len(books)} Vietnamese books, "
        f"{len(items):,} segments (empty lexicon, `segment_max_chars` default). "
        "Regenerate with `uv run python -I tests/corpus/textnorm_review.py`.",
        "",
        "## Corpus-wide flag counts",
        "",
        "| book | segments | digit left | symbol | Hán | roman | foreign | abbr | URL | check-* |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for book in books:
        mine = [i for i in items if i.book == book]

        def count(prefix: str, mine: list[Item] = mine) -> int:
            return sum(1 for i in mine if any(f.startswith(prefix) for f in i.flags))

        lines.append(
            f"| {book} | {len(mine)} | {count('digit')} | {count('symbol')} | {count('Hán')} "
            f"| {count('roman')} | {count('foreign')} | {count('abbr')} | {count('URL')} "
            f"| {count('check')} |"
        )

    used: set[str] = set()
    number = 1
    for title, limit, matches in CATEGORIES:
        # One example per "shape" (digits collapsed): "Chương 1" … "Chương 21" count once.
        shapes: set[str] = set()
        pool: list[Item] = []
        for item in items:
            shape = re.sub(r"\d+", "0", item.display)
            if matches(item.display) and item.display not in used and shape not in shapes:
                shapes.add(shape)
                pool.append(item)
        sample = spread(pool, limit)
        used.update(i.display for i in sample)
        lines += ["", f"## Sample: {title} ({len(sample)} of {len(pool)} distinct)", ""]
        lines += table(sample, number)
        number += len(sample)

    flagged = [i for i in items if any(not f.startswith(("foreign", "abbr")) for f in i.flags)]
    lines += [
        "",
        f"## Flagged outputs outside the samples ({len(flagged)} segments, first 60)",
        "",
        "Segments whose TTS text still has digits, symbols, Hán characters, Roman numerals, "
        "URLs, or a risky reading to check (`check *`).",
        "",
    ]
    lines += table([i for i in flagged if i.display not in used][:60], number)

    symbol_counts: Counter[str] = Counter()
    for item in items:
        symbol_counts.update(leftover_symbols(item.tts))
    lines += [
        "",
        "## Leftover symbols in `text_tts`",
        "",
        "| symbol | code point | count |",
        "|---|---|---|",
    ]
    for sym, n in symbol_counts.most_common(30):
        lines.append(
            f"| `{cell(sym)}` | U+{ord(sym):04X} {unicodedata.name(sym, '?').title()} | {n} |"
        )

    foreign: Counter[str] = Counter()
    for item in items:
        foreign.update(foreign_words(item.tts))
    lines += [
        "",
        "## Foreign / non-Vietnamese words left in `text_tts` (top 80)",
        "",
        "Tokens that are not a valid Vietnamese syllable (lexicon candidates: French and "
        "English words, proper names, romanizations).",
        "",
        "| word | count | word | count | word | count | word | count |",
        "|---|---|---|---|---|---|---|---|",
    ]
    top = foreign.most_common(80)
    for k in range(0, len(top), 4):
        chunk = top[k : k + 4] + [("", 0)] * (4 - len(top[k : k + 4]))
        lines.append("| " + " | ".join(f"{cell(w)} | {n or ''}" for w, n in chunk) + " |")

    abbr: Counter[str] = Counter()
    example: dict[str, str] = {}
    for item in items:
        for tok in abbreviation_tokens(item.tts):
            abbr[tok] += 1
            if tok not in example:
                pos = item.tts.find(tok)
                example[tok] = item.tts[max(0, pos - 40) : pos + len(tok) + 40]
    lines += [
        "",
        "## Abbreviation-like tokens left in `text_tts` (lexicon seeds)",
        "",
        "`[A-ZĐ]{2,}` and `x.y.` tokens that are neither a Vietnamese syllable nor a Roman "
        "numeral, after the built-in abbreviation table was applied.",
        "",
        "| token | count | example |",
        "|---|---|---|",
    ]
    for tok, n in abbr.most_common(80):
        lines.append(f"| `{cell(tok)}` | {n} | {cell(example[tok], 120)} |")
    lines += ["", END, ""]
    return "\n".join(lines)


def main() -> int:
    items = collect()
    generated = render(items)
    if OUT.exists():
        current = OUT.read_text("utf-8")
        head = current.split(BEGIN, 1)[0] if BEGIN in current else current.rstrip() + "\n\n"
        tail = current.split(END, 1)[1].lstrip("\n") if END in current else ""
    else:
        head = "# Text normalization review\n\n"
        tail = ""
    OUT.write_text(head + generated + tail, "utf-8")
    print(f"wrote {OUT} ({len(items):,} segments reviewed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
