"""Front/back matter detection: the review screen's default chapter selection (T5).

Chapters follow the TOC by design, so covers, title pages, copyright/licence pages, colophons,
tables of contents and "about this ebook" pages (Wikisource export's "Bìa trong" / "Giới thiệu",
Project Gutenberg's licence chapter, Standard Ebooks' Imprint / Colophon / Uncopyright) become
chapters too. They are still parsed and stored; :func:`default_selected` only says whether the
review screen should tick them by default.

The heuristic, in order:

1. the title (case-folded, NFC, punctuation trimmed) *is* one of :data:`EXACT_TITLES`
   (short words like ``bìa`` or ``contents`` that would be ambiguous inside a longer title:
   ``Bìa rừng`` is a real chapter);
2. the title *starts with* one of :data:`PREFIXES` (``Copyright ©2020``, ``Mục lục sách``);
3. the title *contains* one of :data:`PHRASES` (unambiguous boilerplate such as
   ``project gutenberg``);
4. the chapter is the first or last one and has almost no text (< :data:`SHORT_CHARS`):
   an image-only cover, a title page, a blank page.

Anything else stays selected: a short chapter in the middle (a part divider, a poem) is kept,
and so is a real preface ("Lời tựa", "Lời nói đầu", "Preface"). If every chapter would be
deselected (a tiny book), all are selected instead: the review never starts empty.
"""

import re
import unicodedata
from collections.abc import Sequence

# Below this many characters (headings included) a first or last chapter is treated as a
# cover / title / blank page.
SHORT_CHARS = 60

EXACT_TITLES = frozenset(
    {
        # cover
        "bìa",
        "bìa sách",
        "bìa trong",
        "bìa trước",
        "bìa sau",
        "bìa 1",
        "bìa 4",
        "trang bìa",
        "cover",
        "front cover",
        "back cover",
        "cover page",
        # title page
        "title",
        "title page",
        "titlepage",
        "half title",
        "half-title",
        "trang tên sách",
        "trang tiêu đề",
        "trang tên",
        # table of contents
        "contents",
        "table of contents",
        "toc",
        "mục lục",
        # about this ebook / export info
        "giới thiệu",
        "lời giới thiệu",
        "thông tin ebook",
        "thông tin sách",
        "about",
        "about this ebook",
        "about this e-book",
        "about this book",
        "about this edition",
        "about this digital edition",
        # licence / imprint / colophon
        "imprint",
        "colophon",
        "license",
        "licence",
        "uncopyright",
        "legal",
        "legal notice",
        "credits",
    }
)

PREFIXES = (
    "copyright",
    "bản quyền",
    "thông tin bản quyền",
    "thông tin xuất bản",
    "giấy phép",
    "mục lục",
    "table of contents",
    "colophon",
    "uncopyright",
    "lời giới thiệu ebook",
    "giới thiệu ebook",
)

PHRASES = (
    "project gutenberg",
    "gutenberg license",
    "gutenberg licence",
    "wikisource",
    "creative commons",
    "about this ebook",
    "about this e-book",
    "about this digital edition",
    "ebook này được",  # "ebook này được thực hiện bởi …"
    "thực hiện ebook",
)

_EDGE_PUNCT = re.compile(r"^[\W_]+|[\W_]+$")
_SPACES = re.compile(r"\s+")


def _normalize(title: str) -> str:
    text = unicodedata.normalize("NFC", title).casefold()
    return _EDGE_PUNCT.sub("", _SPACES.sub(" ", text).strip())


def _starts_with_word(text: str, prefix: str) -> bool:
    """``text`` starts with ``prefix`` followed by the end or a non-letter."""
    if not text.startswith(prefix):
        return False
    rest = text[len(prefix) :]
    return not rest or not rest[0].isalnum()


def is_front_back_matter(title: str, *, char_count: int | None, idx: int, count: int) -> bool:
    """True if chapter ``idx`` (of ``count``) looks like front or back matter."""
    norm = _normalize(title)
    if norm in EXACT_TITLES:
        return True
    if any(_starts_with_word(norm, p) for p in PREFIXES):
        return True
    if any(p in norm for p in PHRASES):
        return True
    at_edge = idx == 0 or idx == count - 1
    return count > 1 and at_edge and char_count is not None and char_count < SHORT_CHARS


def default_selection(chapters: Sequence[tuple[str, int | None]]) -> list[bool]:
    """Review default per chapter (``(title, char_count)`` in book order): False for front/back
    matter, unless that would leave nothing selected."""
    count = len(chapters)
    selected = [
        not is_front_back_matter(title, char_count=chars, idx=idx, count=count)
        for idx, (title, chars) in enumerate(chapters)
    ]
    return selected if any(selected) else [True] * count
