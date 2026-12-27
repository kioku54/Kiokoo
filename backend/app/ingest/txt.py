"""Plain-text books (M3.3).

Decoding: a BOM (UTF-8, UTF-16, UTF-32) wins; else UTF-16 without BOM is recognised by its NUL
bytes; else strict UTF-8; else windows-1258 (the Vietnamese Windows code page, a superset of
windows-1252 for Western text; its combining tone marks are composed by NFC).

Paragraphs: blank lines separate paragraphs. A hard-wrapped file (most lines of a paragraph
close to one width) has its lines joined, with hyphenated breaks undone; otherwise every line
is a paragraph (one-paragraph-per-line files, dialogue). Chapters: see ``chapterize``.

Title and author come from the first lines when they look like a title page ("ĐỒI GIÓ HÚ",
"Tác giả: Emily Brontë"), else the title is the file name.
"""

import codecs
import re
import statistics
from pathlib import PurePosixPath

from app.ingest.chapterize import (
    Para,
    classify,
    clean_text,
    guess_language,
    split_chapters,
)
from app.ingest.errors import IngestError
from app.ingest.html_text import normalize_text
from app.ingest.isbn import find_isbn
from app.ingest.limits import MAX_BOOK_TEXT_CHARS, MAX_TXT_BYTES
from app.ingest.model import BookMetadata, ParsedBook

UNTITLED = "Untitled"
MAX_META_LINE_CHARS = 120
_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_NEWLINES_RE = re.compile(r"\r\n?|[\u2028\u0085]")
_PARAGRAPH_BREAK_RE = re.compile(r"[\u2029\f]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")
_SENTENCE_END = (".", "!", "?", "…", '"', "”", "»", ")", ":")
_AUTHOR_RE = re.compile(
    r"^(?:tác giả|tac gia|author|written by|by|của)\s*[:\-–]?\s*(?P<name>\S.*)$", re.IGNORECASE
)
_NOT_TITLE_RE = re.compile(r"https?://|www\.|\.(?:com|vn|net|org)\b|nguồn|source|isbn", re.I)
_AUTHOR_SPLIT_RE = re.compile(r"\s*(?:;|&|,|\bvà\b|\band\b)\s*")


def decode_text(data: bytes) -> str:
    """Bytes → text (see module docstring for the detection order)."""
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            return data.decode(encoding, errors="replace")
    probe = data[:4096]
    if len(probe) >= 4 and probe.count(b"\x00") >= len(probe) // 4:
        # UTF-16 without BOM: ASCII-range characters have a NUL high byte.
        even_nuls = probe[0::2].count(b"\x00")
        odd_nuls = probe[1::2].count(b"\x00")
        return data.decode("utf-16-be" if even_nuls > odd_nuls else "utf-16-le", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1258", errors="replace")


def text_lines(data: bytes) -> list[str]:
    """Decoded, cleaned lines (NFC, no control characters); form feeds become blank lines."""
    if len(data) > MAX_TXT_BYTES:
        raise IngestError("The book is too long to process.", code="book_too_long")
    text = decode_text(data)
    if len(text) > MAX_BOOK_TEXT_CHARS * 2:
        raise IngestError("The book is too long to process.", code="book_too_long")
    text = _NEWLINES_RE.sub("\n", text)
    text = _PARAGRAPH_BREAK_RE.sub("\n\n", text)
    text = _CONTROL_RE.sub("", clean_text(text))
    return [line.rstrip() for line in text.split("\n")]


def _blocks(lines: list[str]) -> list[list[tuple[int, str]]]:
    """Runs of non-blank lines, with 1-based line numbers."""
    blocks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        if line.strip():
            current.append((number, line))
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _wrap_width(blocks: list[list[tuple[int, str]]]) -> int | None:
    """The wrap width if the text is hard-wrapped, else None.

    In hard-wrapped prose every line of a paragraph but the last is close to the wrap width;
    in one-paragraph-per-line text the line lengths vary widely.
    """
    inner = [len(line.strip()) for block in blocks for _, line in block[:-1]]
    total = sum(len(block) for block in blocks)
    if len(inner) < 5 or len(inner) < total * 0.4:
        return None
    lengths = sorted(inner)
    p90 = lengths[int(len(lengths) * 0.9) - 1] if len(lengths) >= 10 else lengths[-1]
    if p90 > 200 or statistics.median(lengths) < 20:
        return None
    near = sum(1 for n in inner if n >= 0.75 * p90)
    return p90 if near >= 0.6 * len(inner) else None


def join_wrapped(lines: list[str]) -> str:
    """Join the lines of one paragraph, undoing hyphenation at line ends."""
    out = ""
    for line in lines:
        line = line.strip()
        if not out:
            out = line
        elif (re.search(r"\w-$", out) and line[:1].islower()) or out.endswith("\u00ad"):
            out = out[:-1] + line
        else:
            out = f"{out} {line}"
    return out


def paragraphs(lines: list[str], anchor: str = "#line={n}") -> list[Para]:
    blocks = _blocks(lines)
    width = _wrap_width(blocks)
    paras: list[Para] = []

    def emit(chunk: list[tuple[int, str]]) -> None:
        if chunk:
            text = join_wrapped([line for _, line in chunk])
            if text:
                paras.append(Para(text=text, anchor=anchor.format(n=chunk[0][0])))

    for block in blocks:
        if width is None:
            for number, line in block:
                emit([(number, line)])
            continue
        chunk: list[tuple[int, str]] = []
        for number, line in block:
            stripped = line.strip()
            standalone = classify(stripped) != "text"
            indented = line[:1] in (" ", "\t", "\u3000") and line[:2].strip() == ""
            if standalone or (indented and chunk):
                emit(chunk)
                chunk = []
            if standalone:
                emit([(number, line)])
                continue
            chunk.append((number, line))
            if len(stripped) < 0.6 * width and stripped.endswith(_SENTENCE_END):
                emit(chunk)
                chunk = []
        emit(chunk)
    return paras


def _is_title_like(text: str) -> bool:
    return (
        0 < len(text) <= MAX_META_LINE_CHARS
        and not text.endswith((".", ",", ";", ":"))
        and classify(text) == "text"
        and not _NOT_TITLE_RE.search(text)
    )


def _looks_like_name(text: str) -> bool:
    words = text.split()
    return (
        1 <= len(words) <= 6
        and len(text) <= 60
        and not any(ch.isdigit() for ch in text)
        and not text.endswith((".", ",", ";", ":", "!", "?"))
        and all(w[:1].isupper() for w in words)
    )


def split_authors(raw: str) -> tuple[str, ...]:
    names: list[str] = []
    for part in _AUTHOR_SPLIT_RE.split(raw):
        name = normalize_text(part)
        if name and name not in names:
            names.append(name)
    return tuple(names)


def title_page(paras: list[Para]) -> tuple[str | None, tuple[str, ...], int]:
    """(title, authors, number of leading paragraphs used) from a title page, if any."""
    if not paras or not _is_title_like(paras[0].text):
        return None, (), 0
    title = normalize_text(paras[0].text)
    for k, para in enumerate(paras[1:4], start=1):
        match = _AUTHOR_RE.match(para.text.strip())
        if match and len(para.text) <= MAX_META_LINE_CHARS:
            return title, split_authors(match.group("name")), k + 1
    if len(paras) > 1 and _looks_like_name(paras[1].text.strip()) and len(paras) > 2:
        return title, split_authors(paras[1].text), 2
    return title, (), 1


def filename_title(filename: str | None) -> str | None:
    if not filename:
        return None
    stem = PurePosixPath(filename.replace("\\", "/")).stem
    return normalize_text(stem.replace("_", " ")) or None


def parse_txt(data: bytes, *, filename: str | None = None) -> ParsedBook:
    """Parse a plain-text book. Raises IngestError for files without readable text."""
    paras = paragraphs(text_lines(data))
    title, authors, used = title_page(paras)
    chapterized = split_chapters(paras[used:] if used < len(paras) else paras)
    if not chapterized.chapters:
        raise IngestError("The file contains no readable text.", code="no_text")
    sample = [p.text for p in paras[:400]]
    metadata = BookMetadata(
        title=title or filename_title(filename) or UNTITLED,
        authors=authors,
        language=guess_language(sample),
        description=None,
        publisher=None,
        published_year=None,
        isbn=find_isbn(p.text for p in paras[:200]),
        series=None,
        series_index=None,
        tags=(),
        cover=None,
    )
    return ParsedBook(metadata=metadata, chapters=tuple(chapterized.chapters))
