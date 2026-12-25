"""Shared helpers of the real-world EPUB corpus suite: manifest, cached parsing, metrics.

Books are untrusted data: they are only opened through the app's ingest code
(``parse_epub``) and, for the coverage check, through the small independent reference
extractor below (zipfile + lxml with a non-resolving, non-networking parser).
"""

from __future__ import annotations

import io
import re
import time
import tomllib
import unicodedata
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from lxml import etree
from lxml import html as lxml_html

from app.core.config import Settings
from app.ingest import IngestError, ParsedBook, parse_epub
from app.textnorm import EMPTY_LEXICON, SegmentDraft
from app.textnorm.abbreviations import ABBREVIATIONS
from app.textnorm.pipeline import is_vietnamese
from app.textnorm.roman import roman_to_int

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.toml"
CACHE = HERE / ".cache"

MIN_COVERAGE = 0.90
MAX_COVERAGE = 1.01

_XML = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, load_dtd=False)
_HTML = lxml_html.HTMLParser(no_network=True, remove_comments=True, remove_pis=True)

# Chapters that look like front/back matter rather than reading content.
_NOISE_TITLE = re.compile(
    r"^(cover|bìa|title ?page|copyright|table of contents|contents|mục lục|imprint|colophon"
    r"|uncopyright|about|giới thiệu về sách này)$",
    re.IGNORECASE,
)
_NOISE_MIN_CHARS = 40

_DIGIT = re.compile(r"\d")
_ROMAN_TOKEN = re.compile(r"(?<!\w)[IVXLC]{2,}(?!\w)|(?<!\w)[IVX](?=[.:)]|$)")
_ABBR_LIKE = re.compile(r"(?<!\w)[A-ZĐ]{2,}(?!\w)|(?<!\w)(?:[^\W\d_]{1,3}\.){2,}")


@dataclass(frozen=True)
class CorpusBook:
    id: str
    title: str
    source: str
    licence: str
    language: str
    features: tuple[str, ...]
    expect: str

    @property
    def path(self) -> Path:
        return CACHE / f"{self.id}.epub"

    @property
    def vietnamese(self) -> bool:
        return is_vietnamese(self.language)


@cache
def manifest() -> tuple[CorpusBook, ...]:
    with MANIFEST.open("rb") as fh:
        raw = tomllib.load(fh)["book"]
    return tuple(
        CorpusBook(
            id=b["id"],
            title=b["title"],
            source=b["source"],
            licence=b["licence"],
            language=b["language"],
            features=tuple(b.get("features", ())),
            expect=b.get("expect", "ok"),
        )
        for b in raw
    )


def book_by_id(book_id: str) -> CorpusBook:
    return next(b for b in manifest() if b.id == book_id)


# -- parsing (cached per test session) -------------------------------------------------------


@dataclass
class ParseResult:
    book: ParsedBook | None
    error: IngestError | None
    seconds: float


@cache
def parsed(book_id: str) -> ParseResult:
    data = book_by_id(book_id).path.read_bytes()
    start = time.perf_counter()
    try:
        book = parse_epub(data, filename=f"{book_id}.epub")
    except IngestError as exc:
        return ParseResult(None, exc, time.perf_counter() - start)
    return ParseResult(book, None, time.perf_counter() - start)


@dataclass
class SegmentResult:
    chapters: list[list[SegmentDraft]]
    language: str
    max_chars: int
    seconds: float

    @property
    def all(self) -> list[SegmentDraft]:
        return [seg for chapter in self.chapters for seg in chapter]


@cache
def segmented(book_id: str) -> SegmentResult:
    """Segments of every chapter, built exactly like ``parse_book`` does."""
    from app.books.segments import build_book_segments, intro_text

    result = parsed(book_id)
    assert result.book is not None
    meta = result.book.metadata
    language = meta.language or book_by_id(book_id).language
    settings = Settings()
    start = time.perf_counter()
    chapters = build_book_segments(
        result.book.chapters,
        settings=settings,
        lexicon=EMPTY_LEXICON,
        intro=intro_text(meta.title, None, meta.authors),
        language=language,
    )
    return SegmentResult(
        chapters, language, settings.segment_max_chars, time.perf_counter() - start
    )


# -- independent reference extractor ---------------------------------------------------------


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _drop_keeping_tail(el: etree._Element) -> None:
    """Remove ``el`` but keep the text that follows it (``parent.remove`` drops the tail)."""
    parent = el.getparent()
    if parent is None:
        return
    if el.tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


def reference_text_docs(data: bytes) -> list[tuple[str, str]]:
    """(zip path, visible body text) of every linear spine XHTML document except the nav.

    Deliberately simple and independent of ``app.ingest``: no TOC logic, no anchors, no
    footnote handling. Only ``<head>``, scripts, styles and elements marked ``hidden`` are left
    out.
    """
    zf = zipfile.ZipFile(io.BytesIO(data))
    container = etree.fromstring(zf.read("META-INF/container.xml"), parser=_XML)
    opf_path = next(
        str(el.get("full-path")) for el in container.iter() if _local(el.tag) == "rootfile"
    )
    opf_dir = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
    opf = etree.fromstring(zf.read(opf_path), parser=_XML)
    items: dict[str, tuple[str, str, str]] = {}
    for el in opf.iter():
        if _local(el.tag) == "item":
            items[str(el.get("id"))] = (
                str(el.get("href", "")),
                str(el.get("media-type", "")),
                str(el.get("properties", "")),
            )
    names = set(zf.namelist())
    docs: list[tuple[str, str]] = []
    for el in opf.iter():
        if _local(el.tag) != "itemref" or el.get("linear") == "no":
            continue
        href, media_type, properties = items.get(str(el.get("idref")), ("", "", ""))
        if "nav" in properties.split() or "html" not in media_type:
            continue
        name = opf_dir + unquote(href)
        if name not in names:
            continue
        root = lxml_html.fromstring(zf.read(name), parser=_HTML)
        found = root.xpath(
            "//*[local-name()='head' or local-name()='script' or local-name()='style' or @hidden]"
        )
        for bad in found if isinstance(found, list) else []:
            if isinstance(bad, etree._Element):
                _drop_keeping_tail(bad)
        docs.append((name, "".join(str(t) for t in root.itertext())))
    return docs


def letters(text: str) -> int:
    """Number of letters and digits (whitespace and punctuation are not comparable)."""
    return sum(1 for ch in unicodedata.normalize("NFC", text) if ch.isalnum())


@cache
def coverage(book_id: str) -> tuple[int, int]:
    """(letters extracted by parse_epub, letters in the reference extraction)."""
    result = parsed(book_id)
    assert result.book is not None
    ours = sum(letters(b.text) for c in result.book.chapters for b in c.blocks)
    ref = sum(
        letters(text) for _, text in reference_text_docs(book_by_id(book_id).path.read_bytes())
    )
    return ours, ref


# -- heuristics ------------------------------------------------------------------------------


def noise_chapters(book: ParsedBook) -> list[str]:
    """Titles of chapters that look like cover/title/copyright pages."""
    return [
        c.title
        for c in book.chapters
        if _NOISE_TITLE.match(c.title.strip()) or c.char_count < _NOISE_MIN_CHARS
    ]


@dataclass
class TtsLeftovers:
    digits: list[str] = field(default_factory=list)
    roman_headings: list[str] = field(default_factory=list)
    abbreviations: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {
            "digits": len(self.digits),
            "roman_headings": len(self.roman_headings),
            "abbreviations": len(self.abbreviations),
        }


_BUILTIN_ABBR = re.compile(
    "|".join(
        (r"(?<!\w)" if term[0].isalnum() else "")
        + re.escape(term)
        + (r"(?!\w)" if term[-1].isalnum() else "")
        for term, _ in sorted(ABBREVIATIONS, key=lambda item: -len(item[0]))
    )
)


def tts_leftovers(segments: list[SegmentDraft]) -> TtsLeftovers:
    """Segments whose TTS text still contains what the Vietnamese normalizer should remove."""
    out = TtsLeftovers()
    for seg in segments:
        if _DIGIT.search(seg.text_tts):
            out.digits.append(seg.text_tts)
        if seg.kind == "heading":
            for match in _ROMAN_TOKEN.finditer(seg.text_tts):
                if roman_to_int(match.group(0).rstrip(".:)")) is not None:
                    out.roman_headings.append(seg.text_tts)
                    break
        if _BUILTIN_ABBR.search(seg.text_tts):
            out.abbreviations.append(seg.text_tts)
    return out


def abbreviation_like_tokens(texts: list[str]) -> Counter[str]:
    """Frequency of ``[A-ZĐ]{2,}`` and ``x.y.``-style tokens (lexicon seeds)."""
    counter: Counter[str] = Counter()
    for text in texts:
        counter.update(match.group(0) for match in _ABBR_LIKE.finditer(text))
    return counter


def summary_row(book_id: str) -> dict[str, Any]:
    """One row of the terminal/JSON report (only uses already cached results when possible)."""
    book = book_by_id(book_id)
    row: dict[str, Any] = {"id": book_id, "source": book.source, "licence": book.licence}
    result = parsed(book_id)
    row["parse_s"] = round(result.seconds, 2)
    if result.book is None:
        row["result"] = f"IngestError: {result.error}"
        return row
    row["chapters"] = len(result.book.chapters)
    row["chars"] = sum(c.char_count for c in result.book.chapters)
    ours, ref = coverage(book_id)
    row["coverage"] = round(ours / ref, 3) if ref else None
    row["noise"] = len(noise_chapters(result.book))
    seg = segmented(book_id)
    row["segments"] = len(seg.all)
    row["segment_s"] = round(seg.seconds, 2)
    if book.vietnamese:
        row.update(tts_leftovers(seg.all).counts())
    return row
