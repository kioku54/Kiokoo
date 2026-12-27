"""Chapters from plain paragraphs (TXT, and PDF without a usable outline).

Shared by ``txt.py`` and ``pdf.py``. Input is the book's paragraphs in reading order, each with
an anchor (``#line=12``, ``#page=3``) used as the chapter's ``source_href``.

Splitting, in order of preference:

1. Heading lines: "Chương 1", "CHƯƠNG I", "Hồi thứ ba", "Chapter 2", "Lời mở đầu", a line that
   is only a roman numeral, … Group headings ("Phần I", "Quyển 2", "Part One") give the
   ``group_title`` of the chapters after them, or are the chapters when there is no chapter
   heading at all. A bare heading ("CHƯƠNG 1") followed by a short title line becomes
   "CHƯƠNG 1: TITLE".
2. Separator lines (``***``, ``* * *``, ``---``) when there are no headings.
3. Fixed-size chunks of about ``CHUNK_TARGET_CHARS``, never cutting a paragraph.

A heading without any text before the next heading (a table of contents, a part title page)
produces no chapter. Text before the first heading (title page, copyright notice, table of
contents) becomes a "Mở đầu" chapter only if it is long enough to be real content.
"""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from app.ingest.errors import IngestError
from app.ingest.html_text import normalize_text
from app.ingest.limits import MAX_BOOK_BLOCKS, MAX_BOOK_TEXT_CHARS
from app.ingest.model import Block, ParsedChapter

MAX_TITLE_CHARS = 200
MAX_HEADING_CHARS = 100
SUBTITLE_MAX_CHARS = 80
# Front matter shorter than this (title page, copyright, TOC) is not read aloud.
FRONT_MATTER_MIN_CHARS = 2000
FRONT_MATTER_TITLE = "Mở đầu"
# Fixed-size chapters when the text has no structure (~20 minutes of speech).
CHUNK_TARGET_CHARS = 20_000
CHUNK_TITLE = "Phần {n}"
FALLBACK_TITLE = "Chương {n}"
# Paragraphs longer than this are cut at sentence ends (a TXT without line breaks).
MAX_PARAGRAPH_CHARS = 4000

_VI_NUMBERS = (
    "một|hai|ba|bốn|tư|năm|lăm|sáu|bảy|bẩy|tám|chín|mười|mươi|mốt|linh|lẻ|trăm|"
    "thứ|nhất|nhì|cuối|cuối cùng"
)
_EN_NUMBERS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    "fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|"
    "eighty|ninety|hundred|first|second|third|fourth|fifth|last|final"
)
_WORD = rf"(?:{_VI_NUMBERS}|{_EN_NUMBERS})"
_NUMBER = rf"(?:\d{{1,4}}|[ivxlcdm]{{1,8}}|{_WORD}(?:[\s-]+{_WORD})*)"
_CHAPTER_KEYWORDS = r"chương|chuong|hồi|hoi|chapter|chap\."
_GROUP_KEYWORDS = r"phần|phan|quyển|quyen|tập|part|book|volume|vol\."
_TAIL = r"(?:\s*[:.\-–—)]\s*(?P<title>.*)|\s+(?P<rest>\S.*))?"
_CHAPTER_RE = re.compile(rf"^(?:{_CHAPTER_KEYWORDS})\s*{_NUMBER}\b{_TAIL}$")
_GROUP_RE = re.compile(rf"^(?:{_GROUP_KEYWORDS})\s*{_NUMBER}\b{_TAIL}$")
_NAMED_RE = re.compile(
    r"^(?:lời mở đầu|lời nói đầu|mở đầu|lời tựa|tựa|lời giới thiệu|giới thiệu|lời bạt|"
    r"lời kết|phần kết|kết|đoạn kết|vĩ thanh|phụ lục|tiết tử|"
    r"prologue|epilogue|preface|foreword|introduction|afterword|appendix)"
    r"(?:\s*[:.\-–—]\s*.*)?$"
)
_ROMAN_LINE_RE = re.compile(r"^[IVXLCDM]{1,8}\.?$")
_SEPARATOR_RE = re.compile(r"^(?:[*~=#•·◆◇❖✻✽✱_—–-]\s*){3,}$")
# Table of contents lines: dot leaders.
_LEADER_RE = re.compile(r"\.{4,}|…{2,}|(?:\.\s){3,}|_{4,}")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?…])[\"'”»)\]]*\s+")
_TITLE_END_PUNCT = (".", ",", ";", "!", "?", "…", ":")
_LIGATURES_RE = re.compile("[\ufb00-\ufb06]")
_SPACE_BEFORE_MARK_RE = re.compile(r"[ \t]+(?=[\u0300-\u036f])")

ParaKind = Literal["chapter", "group", "separator", "text"]


@dataclass(frozen=True)
class Para:
    text: str
    anchor: str  # "#line=12", "#page=3": source_href of a chapter starting here


@dataclass
class Section:
    """A chapter before validation: an explicit title (or None) and its paragraphs."""

    title: str | None
    group_title: str | None
    paras: list[Para] = field(default_factory=list)
    headings: set[int] = field(default_factory=set)  # indexes in `paras` of heading lines


@dataclass(frozen=True)
class Chapterized:
    chapters: list[ParsedChapter]
    front_matter: list[Para]  # before the first heading (or the first paragraphs)


def clean_text(text: str) -> str:
    """NFC, ligatures expanded, stray spaces before combining marks removed; keeps newlines."""
    text = _LIGATURES_RE.sub(lambda m: unicodedata.normalize("NFKC", m.group()), text)
    text = _SPACE_BEFORE_MARK_RE.sub("", text)
    return unicodedata.normalize("NFC", text)


def classify(text: str) -> ParaKind:
    if len(text) > MAX_HEADING_CHARS:
        return "text"
    if _SEPARATOR_RE.match(text):
        return "separator"
    if _LEADER_RE.search(text) or text.endswith((",", ";")):
        return "text"
    if _ROMAN_LINE_RE.match(text):
        return "chapter"
    folded = text.casefold()
    if _CHAPTER_RE.match(folded) or _NAMED_RE.match(folded):
        return "chapter"
    if _GROUP_RE.match(folded):
        return "group"
    return "text"


def is_bare_heading(text: str) -> bool:
    """A heading with only its keyword and number ("CHƯƠNG 1", "Phần II", "IV")."""
    folded = text.casefold()
    match = _CHAPTER_RE.match(folded) or _GROUP_RE.match(folded)
    if match is None:
        return bool(_ROMAN_LINE_RE.match(text))
    return not (match.group("title") or match.group("rest"))


def _is_subtitle(text: str) -> bool:
    return (
        0 < len(text) <= SUBTITLE_MAX_CHARS
        and not text.endswith(_TITLE_END_PUNCT)
        and classify(text) == "text"
    )


def split_chapters(paras: Sequence[Para]) -> Chapterized:
    """Chapters of a book given as paragraphs, by headings, separators, else fixed size."""
    kinds: list[ParaKind] = [classify(p.text) for p in paras]
    chapter_level = sum(k == "chapter" for k in kinds)
    group_level = sum(k == "group" for k in kinds)
    # A lone roman numeral line is only a heading if the book uses them as such.
    roman = [i for i, p in enumerate(paras) if _ROMAN_LINE_RE.match(p.text)]
    if len(roman) < 2:
        for i in roman:
            kinds[i] = "text"
        chapter_level -= len(roman)

    if chapter_level or group_level:
        sections, front = _by_headings(paras, kinds, groups_are_chapters=not chapter_level)
    elif sum(k == "separator" for k in kinds) >= 2:
        sections, front = _by_separators(paras, kinds)
    else:
        return Chapterized(chapters=finalize(_by_size(paras)), front_matter=list(paras[:10]))
    if sum(len(p.text) for p in front) >= FRONT_MATTER_MIN_CHARS:
        sections.insert(0, Section(title=FRONT_MATTER_TITLE, group_title=None, paras=front))
    return Chapterized(chapters=finalize(sections), front_matter=front)


def _by_headings(
    paras: Sequence[Para], kinds: list[ParaKind], *, groups_are_chapters: bool
) -> tuple[list[Section], list[Para]]:
    front: list[Para] = []
    sections: list[Section] = []
    group: str | None = None
    # A group heading and its text, prepended to the next chapter.
    pending: list[Para] = []
    pending_heads: set[int] = set()
    i = 0
    while i < len(paras):
        para, kind = paras[i], kinds[i]
        if kind == "group" and groups_are_chapters:
            kind = "chapter"
        if kind == "separator":
            i += 1
            continue
        if kind in ("chapter", "group"):
            title = para.text
            heading = [para]
            nxt = paras[i + 1] if i + 1 < len(paras) else None
            if nxt is not None and is_bare_heading(para.text) and _is_subtitle(nxt.text):
                title = f"{para.text}: {nxt.text}"
                heading.append(nxt)
                i += 1
            if kind == "group":
                group = title
                pending = heading
                pending_heads = set(range(len(heading)))
            else:
                start = len(pending)
                sections.append(
                    Section(
                        title=title,
                        group_title=group,
                        paras=[*pending, *heading],
                        headings=pending_heads | set(range(start, start + len(heading))),
                    )
                )
                pending, pending_heads = [], set()
        elif pending:
            pending.append(para)
        elif sections:
            sections[-1].paras.append(para)
        else:
            front.append(para)
        i += 1
    # Text of a trailing group heading with no chapter after it.
    if pending and sections:
        sections[-1].paras.extend(pending)
    return sections, front


def _by_separators(
    paras: Sequence[Para], kinds: list[ParaKind]
) -> tuple[list[Section], list[Para]]:
    sections: list[Section] = [Section(title=None, group_title=None)]
    for para, kind in zip(paras, kinds, strict=True):
        if kind == "separator":
            if sections[-1].paras:
                sections.append(Section(title=None, group_title=None))
            continue
        sections[-1].paras.append(para)
    return sections, []


def _by_size(paras: Sequence[Para]) -> list[Section]:
    sections: list[Section] = []
    size = 0
    for para in paras:
        if is_separator(para.text):
            continue
        if not sections or size >= CHUNK_TARGET_CHARS:
            title = CHUNK_TITLE.format(n=len(sections) + 1)
            sections.append(Section(title=title, group_title=None))
            size = 0
        sections[-1].paras.append(para)
        size += len(para.text)
    # A short last chunk joins the previous one.
    if len(sections) > 1 and size < CHUNK_TARGET_CHARS // 4:
        sections[-2].paras.extend(sections.pop().paras)
    return sections


def is_separator(text: str) -> bool:
    return bool(_SEPARATOR_RE.match(text))


def split_long_paragraph(text: str, limit: int = MAX_PARAGRAPH_CHARS) -> list[str]:
    """Cut a very long paragraph at sentence ends (else at spaces) into pieces <= ``limit``."""
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE_END_RE.split(text):
        while len(sentence) > limit:  # one "sentence" longer than the limit: cut at a space
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if current:
                pieces.append(current)
                current = ""
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > limit:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        pieces.append(current)
    return [p for p in pieces if p]


def finalize(sections: Iterable[Section]) -> list[ParsedChapter]:
    """Validated chapters: blocks built, empty sections dropped, titles clipped, book size
    checked against the global limits."""
    chapters: list[ParsedChapter] = []
    chars = blocks_total = 0
    for section in sections:
        blocks: list[Block] = []
        for k, para in enumerate(section.paras):
            text = normalize_text(para.text)
            if not text:
                continue
            if k in section.headings:
                blocks.append(Block(kind="heading", text=text))
            else:
                blocks.extend(Block(kind="paragraph", text=t) for t in split_long_paragraph(text))
        if not any(block.kind == "paragraph" for block in blocks):
            continue
        chars += sum(len(block.text) for block in blocks)
        blocks_total += len(blocks)
        if chars > MAX_BOOK_TEXT_CHARS or blocks_total > MAX_BOOK_BLOCKS:
            raise IngestError("The book is too long to process.", code="book_too_long")
        n = len(chapters) + 1
        chapters.append(
            ParsedChapter(
                idx=len(chapters),
                title=clip_title(section.title or "") or FALLBACK_TITLE.format(n=n),
                group_title=clip_title(section.group_title or "") or None,
                source_href=section.paras[0].anchor,
                blocks=tuple(blocks),
            )
        )
    return chapters


def clip_title(title: str) -> str:
    title = normalize_text(title)
    if len(title) <= MAX_TITLE_CHARS:
        return title
    return title[: MAX_TITLE_CHARS - 1].rstrip() + "…"


# In NFD: đ, and the combining marks of Vietnamese (tones, breve, circumflex, horn).
_VI_LETTERS = frozenset("đĐ")
_VI_MARKS = frozenset("\u0300\u0301\u0303\u0309\u0323\u0306\u0302\u031b")


def guess_language(texts: Iterable[str], sample_chars: int = 20_000) -> str | None:
    """ "vi" if the sample has Vietnamese letters or tone marks, else None (unknown)."""
    letters = vi = 0
    for text in texts:
        for ch in unicodedata.normalize("NFD", text):
            if ch.isalpha():
                letters += 1
                vi += ch in _VI_LETTERS
            elif ch in _VI_MARKS:
                vi += 1
        if letters >= sample_chars:
            break
    return "vi" if letters and vi / letters >= 0.02 else None
