"""PDF books with a text layer (M3.3, architecture Part I §3, risk A§12). No OCR.

Text: pypdf (BSD) extracts each page's text layer. A PDF without a usable text layer (scans,
fonts without a Unicode mapping) fails with ``pdf_no_text_layer``; a password-protected one
with ``pdf_encrypted`` (owner-password-only PDFs open with the empty user password).

Clean-up: running headers/footers (a line at the top or bottom of many pages, digits ignored,
e.g. "Đồi gió hú — 12") and page numbers are removed; lines are joined into paragraphs (a
short line ending a sentence ends a paragraph), hyphenated line breaks are undone, ligatures
expanded and the text NFC-normalised (Vietnamese diacritics).

Chapters: the PDF outline (bookmarks) when it has at least two entries pointing into the book:
leaves are chapters, parents give ``group_title`` (as for an EPUB TOC); a chapter starts at the
line of its page that repeats its title, else at the top of the page. Without an outline the
heading heuristics of ``chapterize`` apply.

Metadata: the info dictionary (Title, Author, Subject, Keywords), the catalog ``/Lang``, an
ISBN printed in the first or last pages, and as cover the JPEG image of an image-only first
page (re-encoded like EPUB covers; other image types would need decoding and are skipped).

Hardening (security review T3): stricter pypdf decoding limits for the duration of the parse,
a page limit, a per-page and per-document budget of decoded content bytes counted per
reference (amplification), an operator-level wall-clock deadline, and the global book size
limits. Any parser failure on a malformed file becomes ``pdf_invalid``.
"""

import io
import math
import re
import time
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from pypdf import PdfReader, apply_configuration
from pypdf.errors import FileNotDecryptedError, LimitReachedError
from pypdf.generic import ArrayObject, Destination, DictionaryObject, StreamObject

from app.ingest.chapterize import (
    FRONT_MATTER_MIN_CHARS,
    FRONT_MATTER_TITLE,
    Para,
    Section,
    classify,
    clean_text,
    clip_title,
    finalize,
    guess_language,
    split_chapters,
)
from app.ingest.errors import IngestError
from app.ingest.html_text import normalize_text
from app.ingest.isbn import find_isbn
from app.ingest.limits import (
    MAX_BOOK_TEXT_CHARS,
    MAX_PDF_OUTLINE_DEPTH,
    MAX_PDF_OUTLINE_ITEMS,
    MAX_PDF_PAGE_CONTENT_BYTES,
    MAX_PDF_PAGES,
    MAX_PDF_STREAM_BYTES,
    MAX_PDF_TOTAL_CONTENT_BYTES,
    PDF_PARSE_TIMEOUT_S,
)
from app.ingest.metadata import process_cover
from app.ingest.model import BookMetadata, Cover, ParsedBook, ParsedChapter
from app.ingest.txt import filename_title, join_wrapped, split_authors

UNTITLED = "Untitled"
PAGE_ANCHOR = "#page={n}"
# Edge lines (top/bottom) per page considered as running header/footer candidates.
EDGE_LINES = 2
# A normalised edge line on at least this share of the pages (and >= 3 pages) is running.
RUNNING_LINE_MIN_SHARE = 0.3
# Text-layer checks: letters per page with text, share of pages with text, garbage share.
MIN_PAGE_LETTERS = 30
MIN_TEXT_PAGE_SHARE = 0.3
MAX_GARBAGE_SHARE = 0.3
MAX_CONTENT_STREAMS_PER_PAGE = 1000
# Deadline checks while pypdf walks a page's operators.
_OPS_PER_DEADLINE_CHECK = 2000
# Cover: an image-only first page with a JPEG of at least this size.
COVER_MIN_SIDE = 200
COVER_MAX_ENCODED_BYTES = 20 * 1024 * 1024
COVER_PAGE_MAX_CHARS = 200

_PYPDF_LIMITS: dict[str, Any] = {
    "zlib_maximum_output_length": MAX_PDF_STREAM_BYTES,
    "lzw_maximum_output_length": MAX_PDF_STREAM_BYTES,
    "run_length_maximum_output_length": MAX_PDF_STREAM_BYTES,
    "brotli_maximum_output_length": MAX_PDF_STREAM_BYTES,
    "ascii85_maximum_output_length": MAX_PDF_STREAM_BYTES,
    "jbig2_maximum_output_length": MAX_PDF_STREAM_BYTES,
    "array_based_stream_maximum_output_length": MAX_PDF_STREAM_BYTES,
    "maximum_declared_stream_length": MAX_PDF_STREAM_BYTES * 4,
    "image_maximum_buffer_size": MAX_PDF_STREAM_BYTES,
    "outline_maximum_entries": MAX_PDF_OUTLINE_ITEMS,
    "outline_maximum_depth": MAX_PDF_OUTLINE_DEPTH,
    "page_tree_maximum_entries": MAX_PDF_PAGES * 2,
    "page_tree_maximum_page_entries": MAX_PDF_PAGES * 4,
}

_PAGE_NUMBER_RE = re.compile(
    r"^[-–—\s]*(?:trang|page|tr\.|p\.)?\s*(?:\d{1,4}|[ivxlc]{1,7})"
    r"(?:\s*(?:/|of|trên)\s*\d{1,4})?[-–—\s]*$"
)
_DIGITS_RE = re.compile(r"\d+")
_WS_RE = re.compile(r"\s+")
_SENTENCE_END = (".", "!", "?", "…", '"', "”", "»", ")", ":")
_GARBAGE_RE = re.compile("[\ufffd\ue000-\uf8ff\x00-\x08\x0b\x0e-\x1f]")
_JUNK_TITLE_RE = re.compile(
    r"^(?:untitled|document\d*|untitled document|bản sao|copy|title|tiêu đề)$"
    r"|\.(?:docx?|pdf|indd|txt|rtf|odt|pages|tex|qxd|p65)$",
    re.IGNORECASE,
)
_PRODUCER_PREFIX_RE = re.compile(r"^microsoft (?:word|powerpoint) - ", re.IGNORECASE)
_KEYWORD_SPLIT_RE = re.compile(r"\s*[;,]\s*")


class _Timeout(Exception):
    pass


@dataclass(frozen=True)
class _Line:
    page: int  # 0-based
    text: str


@dataclass(frozen=True)
class _Leaf:
    title: str
    group_title: str | None
    page: int
    lead_in: tuple[int, ...]  # pages of parents whose first chapter is this leaf


def parse_pdf(data: bytes, *, filename: str | None = None) -> ParsedBook:
    """Parse a PDF with a text layer into metadata and chapters. Raises IngestError."""
    with apply_configuration(**_PYPDF_LIMITS):
        try:
            return _parse(data, filename)
        except IngestError:
            raise
        except _Timeout as exc:
            raise IngestError("The PDF takes too long to read.", code="pdf_timeout") from exc
        except LimitReachedError as exc:
            raise IngestError(
                "The PDF contains data that is too large to read.", code="book_too_long"
            ) from exc
        except RecursionError as exc:
            raise IngestError(
                "The PDF structure is too deeply nested to read.", code="pdf_invalid"
            ) from exc
        except MemoryError:
            raise
        except Exception as exc:  # pypdf raises many exception types on malformed files
            raise IngestError("The PDF is damaged and cannot be read.", code="pdf_invalid") from exc


def _parse(data: bytes, filename: str | None) -> ParsedBook:
    reader = PdfReader(io.BytesIO(data), strict=False)
    _decrypt(reader)
    try:
        page_count = len(reader.pages)
    except FileNotDecryptedError as exc:
        raise _encrypted() from exc
    if page_count > MAX_PDF_PAGES:
        raise IngestError("The PDF has too many pages to process.", code="book_too_long")
    if page_count == 0:
        raise IngestError("The PDF has no pages.", code="pdf_no_text_layer")

    pages = _extract_pages(reader, page_count)
    _check_text_layer(pages)
    pages = remove_running_lines(pages)
    lines = [_Line(page=i, text=t) for i, page in enumerate(pages) for t in page if t.strip()]
    width = typical_width(line.text for line in lines)

    chapters = _chapters_from_outline(reader, lines, width) or []
    front: list[Para] = []
    if not chapters:
        chapterized = split_chapters(pdf_paragraphs(lines, width))
        chapters, front = chapterized.chapters, chapterized.front_matter
    if not chapters:
        raise IngestError("The PDF contains no readable text.", code="pdf_no_text_layer")

    first_pages = [" ".join(p) for p in pages[:10]] + [" ".join(p) for p in pages[-3:]]
    metadata = _metadata(reader, pages, first_pages, filename, front)
    return ParsedBook(metadata=metadata, chapters=tuple(chapters))


def _encrypted() -> IngestError:
    return IngestError(
        "The PDF is password-protected. Remove the password and upload it again.",
        code="pdf_encrypted",
    )


def _decrypt(reader: PdfReader) -> None:
    if not reader.is_encrypted:
        return
    try:
        ok = reader.decrypt("")
    except Exception as exc:  # unsupported algorithm, damaged encryption dictionary
        raise _encrypted() from exc
    if not ok:
        raise _encrypted()


# -- text extraction ---------------------------------------------------------------------------


class _ContentBudget:
    def __init__(self) -> None:
        self.total = 0

    def spend_page(self, page: DictionaryObject) -> None:
        """Decode the page's content streams once, counting each reference, before pypdf
        concatenates them (a /Contents array can repeat one huge stream many times)."""
        contents = page.get("/Contents")
        obj = contents.get_object() if contents is not None else None
        streams = list(obj) if isinstance(obj, ArrayObject) else [obj] if obj is not None else []
        if len(streams) > MAX_CONTENT_STREAMS_PER_PAGE:
            raise IngestError(
                "The PDF contains a page that is too large to read.", code="book_too_long"
            )
        size = 0
        for ref in streams:
            stream = ref.get_object()
            if isinstance(stream, StreamObject):
                size += len(stream.get_data())
            if size > MAX_PDF_PAGE_CONTENT_BYTES:
                raise IngestError(
                    "The PDF contains a page that is too large to read.", code="book_too_long"
                )
        self.total += size
        if self.total > MAX_PDF_TOTAL_CONTENT_BYTES:
            raise IngestError("The PDF is too large to process.", code="book_too_long")


def _deadline_guard(deadline: float) -> Callable[..., None]:
    ops = 0

    def guard(*_args: Any) -> None:
        nonlocal ops
        ops += 1
        if ops % _OPS_PER_DEADLINE_CHECK == 0 and time.monotonic() > deadline:
            raise _Timeout

    return guard


def _extract_pages(reader: PdfReader, page_count: int) -> list[list[str]]:
    deadline = time.monotonic() + PDF_PARSE_TIMEOUT_S
    budget = _ContentBudget()
    guard = _deadline_guard(deadline)
    total = 0
    pages: list[list[str]] = []
    for index in range(page_count):
        if time.monotonic() > deadline:
            raise _Timeout
        page = reader.pages[index]
        budget.spend_page(page)
        text = page.extract_text(visitor_operand_before=guard) or ""
        total += len(text)
        if total > MAX_BOOK_TEXT_CHARS * 2:
            raise IngestError("The book is too long to process.", code="book_too_long")
        text = clean_text(text)
        pages.append([_WS_RE.sub(" ", line).strip() for line in text.splitlines()])
    return pages


def _check_text_layer(pages: Sequence[Sequence[str]]) -> None:
    letters = garbage = text_pages = 0
    for page in pages:
        page_letters = 0
        for line in page:
            page_letters += sum(ch.isalnum() for ch in line)
            garbage += len(_GARBAGE_RE.findall(line))
        letters += page_letters
        text_pages += page_letters >= MIN_PAGE_LETTERS
    if text_pages == 0 or text_pages < MIN_TEXT_PAGE_SHARE * len(pages):
        raise IngestError(
            "The PDF has no text layer (it looks scanned). Only PDFs with selectable text "
            "are supported.",
            code="pdf_no_text_layer",
        )
    if garbage > MAX_GARBAGE_SHARE * (letters + garbage):
        raise IngestError(
            "The PDF's text cannot be read (its fonts have no character mapping).",
            code="pdf_no_text_layer",
        )


# -- headers, footers, paragraphs --------------------------------------------------------------


def _edge_indexes(page: Sequence[str]) -> list[int]:
    filled = [i for i, line in enumerate(page) if line.strip()]
    return sorted(set(filled[:EDGE_LINES] + filled[-EDGE_LINES:]))


def _running_key(line: str) -> str:
    return _DIGITS_RE.sub("#", line.casefold()).strip()


def is_page_number(line: str) -> bool:
    return bool(_PAGE_NUMBER_RE.match(line.casefold()))


def remove_running_lines(pages: Sequence[Sequence[str]]) -> list[list[str]]:
    """Drop page numbers and lines repeated at the top/bottom of many pages."""
    keys: Counter[str] = Counter()
    exact: Counter[str] = Counter()
    for page in pages:
        edges = _edge_indexes(page)
        keys.update({_running_key(page[i]) for i in edges})
        exact.update({page[i] for i in edges})
    text_pages = sum(1 for page in pages if any(line.strip() for line in page))
    threshold = max(3, math.ceil(RUNNING_LINE_MIN_SHARE * text_pages))
    result: list[list[str]] = []
    for page in pages:
        drop: set[int] = set()
        for i in _edge_indexes(page):
            line = page[i]
            if is_page_number(line):
                drop.add(i)
            elif keys[_running_key(line)] >= threshold:
                # "Chương 3" at the top of one page is a chapter start, not a running header.
                if classify(line) != "text" and exact[line] == 1:
                    continue
                drop.add(i)
        result.append([line for i, line in enumerate(page) if i not in drop])
    return result


def typical_width(lines: Iterator[str] | Sequence[str]) -> int:
    lengths = sorted(len(line) for line in lines if len(line) >= 20)
    if not lengths:
        return 60
    return lengths[min(len(lengths) - 1, int(len(lengths) * 0.8))]


def pdf_paragraphs(lines: Sequence[_Line], width: int) -> list[Para]:
    """Join a run of PDF lines into paragraphs; headings and separators stay alone."""
    paras: list[Para] = []
    chunk: list[_Line] = []

    def emit() -> None:
        if chunk:
            text = join_wrapped([line.text for line in chunk])
            if text:
                paras.append(Para(text=text, anchor=PAGE_ANCHOR.format(n=chunk[0].page + 1)))
            chunk.clear()

    for line in lines:
        text = line.text.strip()
        if not text:
            emit()
            continue
        if classify(text) != "text":
            emit()
            chunk.append(line)
            emit()
            continue
        chunk.append(line)
        if len(text) < 0.5 * width or (len(text) < 0.8 * width and text.endswith(_SENTENCE_END)):
            emit()
    emit()
    return paras


# -- outline -----------------------------------------------------------------------------------


def _outline_leaves(reader: PdfReader) -> list[_Leaf]:
    try:
        outline = reader.outline
    except LimitReachedError:
        raise
    except Exception:
        return []
    leaves: list[_Leaf] = []
    seen = 0

    def page_of(dest: Destination) -> int | None:
        try:
            page = reader.get_destination_page_number(dest)
        except Exception:
            return None
        return page if page is not None and page >= 0 else None

    def walk(items: list[Any], group: str | None, carry: list[int], depth: int) -> None:
        nonlocal seen
        if depth > MAX_PDF_OUTLINE_DEPTH:
            return
        for i, item in enumerate(items):
            if not isinstance(item, Destination):
                continue
            seen += 1
            if seen > MAX_PDF_OUTLINE_ITEMS:
                return
            nxt = items[i + 1] if i + 1 < len(items) else None
            children = nxt if isinstance(nxt, list) else None
            title = normalize_text(str(item.title or ""))
            page = page_of(item)
            if children:
                if page is not None:
                    carry.append(page)
                walk(children, title or group, carry, depth + 1)
            elif page is not None:
                leaves.append(_Leaf(title, group, page, tuple(carry)))
                carry.clear()

    walk(list(outline), None, [], 0)
    return leaves


def _find_title_line(lines: Sequence[_Line], start: int, page: int, title: str) -> int:
    """Index in ``lines`` where a chapter titled ``title`` starts on ``page`` (its heading
    line if the page repeats the title, else the page's first line)."""
    folded = title.casefold()
    for k in range(start, len(lines)):
        line = lines[k]
        if line.page != page:
            break
        candidate = line.text.casefold()
        if folded and (
            candidate == folded
            or (len(candidate) >= 4 and folded.startswith(candidate))
            or candidate.startswith(folded)
        ):
            return k
    return start


def _chapters_from_outline(
    reader: PdfReader, lines: Sequence[_Line], width: int
) -> list[ParsedChapter] | None:
    leaves = _outline_leaves(reader)
    if len({leaf.page for leaf in leaves}) < 2:
        return None
    # First line of each page (or of the next page with text), by binary search.
    first_line: dict[int, int] = {}
    for k, line in enumerate(lines):
        first_line.setdefault(line.page, k)
    text_pages = sorted(first_line)

    def line_at_page(page: int) -> int:
        i = bisect_left(text_pages, page)
        return first_line[text_pages[i]] if i < len(text_pages) else len(lines)

    located = [
        (leaf, _find_title_line(lines, line_at_page(leaf.page), leaf.page, leaf.title))
        for leaf in leaves
    ]
    raw_starts = sorted(k for _, k in located)
    starts: list[int] = []
    for leaf, pos in located:
        start = pos
        for page in leaf.lead_in:
            lead = line_at_page(page)
            if lead >= start:
                continue
            # Claim the parent's pages only if no other chapter starts in between.
            i = bisect_left(raw_starts, lead)
            if i < len(raw_starts) and raw_starts[i] < pos:
                continue
            start = lead
        starts.append(start)

    ordered = sorted(zip(starts, range(len(located)), strict=True))
    sections: list[Section] = []
    first_start = ordered[0][0] if ordered else len(lines)
    front = pdf_paragraphs(lines[:first_start], width)
    if sum(len(p.text) for p in front) >= FRONT_MATTER_MIN_CHARS:
        sections.append(Section(title=FRONT_MATTER_TITLE, group_title=None, paras=front))
    for n, (start, i) in enumerate(ordered):
        end = ordered[n + 1][0] if n + 1 < len(ordered) else len(lines)
        leaf = located[i][0]
        paras = pdf_paragraphs(lines[start:end], width)
        heads = {
            k
            for k, para in enumerate(paras[:3])
            if leaf.title and para.text.casefold().startswith(leaf.title.casefold()[:40])
        }
        sections.append(
            Section(title=leaf.title, group_title=leaf.group_title, paras=paras, headings=heads)
        )
    chapters = finalize(sections)
    return chapters or None


# -- metadata ----------------------------------------------------------------------------------


def _info(reader: PdfReader, key: str) -> str | None:
    try:
        info = reader.metadata
        value = info.get(key) if info is not None else None
    except Exception:
        return None
    if value is None:
        return None
    text = normalize_text(clean_text(str(value)))
    return text or None


def clean_info_title(raw: str | None) -> str | None:
    if not raw:
        return None
    title = _PRODUCER_PREFIX_RE.sub("", raw).strip()
    if not title or _JUNK_TITLE_RE.search(title):
        return None
    return clip_title(title)


def _language(reader: PdfReader) -> str | None:
    try:
        root = reader.trailer["/Root"].get_object()
        lang = root.get("/Lang") if isinstance(root, DictionaryObject) else None
    except Exception:
        return None
    if lang is None:
        return None
    value = normalize_text(str(lang))
    return value if 2 <= len(value) <= 35 and value.lower() not in {"und", "x-unknown"} else None


def _cover(reader: PdfReader, first_page_text: str) -> Cover | None:
    """The largest JPEG of an image-only first page (its bytes are not decoded by pypdf)."""
    if len(first_page_text) > COVER_PAGE_MAX_CHARS:
        return None
    try:
        resources = reader.pages[0].get("/Resources")
        xobjects = resources.get_object().get("/XObject") if resources is not None else None
        xobjects = xobjects.get_object() if xobjects is not None else None
        if not isinstance(xobjects, DictionaryObject):
            return None
        best: tuple[int, bytes] | None = None
        for ref in list(xobjects.values())[:50]:
            image = ref.get_object()
            if not isinstance(image, StreamObject) or image.get("/Subtype") != "/Image":
                continue
            filters = image.get("/Filter")
            names = list(filters) if isinstance(filters, ArrayObject) else [filters]
            if names != ["/DCTDecode"]:
                continue
            w, h = int(image.get("/Width", 0)), int(image.get("/Height", 0))
            raw = image._data  # the encoded JPEG bytes
            if min(w, h) < COVER_MIN_SIDE or len(raw) > COVER_MAX_ENCODED_BYTES:
                continue
            if best is None or w * h > best[0]:
                best = (w * h, bytes(raw))
    except Exception:
        return None
    return process_cover(best[1]) if best else None


def _metadata(
    reader: PdfReader,
    pages: Sequence[Sequence[str]],
    sample_pages: list[str],
    filename: str | None,
    front: Sequence[Para],
) -> BookMetadata:
    subject = _info(reader, "/Subject")
    keywords = _info(reader, "/Keywords")
    author = _info(reader, "/Author")
    tags: list[str] = []
    for part in _KEYWORD_SPLIT_RE.split(keywords or ""):
        tag = normalize_text(part)
        if tag and tag.casefold() not in {t.casefold() for t in tags}:
            tags.append(tag)
    title = clean_info_title(_info(reader, "/Title")) or filename_title(filename) or UNTITLED
    isbn = find_isbn([subject or "", keywords or "", *sample_pages])
    language = _language(reader) or guess_language(
        [*(p.text for p in front), *(line for page in pages[:50] for line in page)]
    )
    return BookMetadata(
        title=title,
        authors=split_authors(author) if author else (),
        language=language,
        description=subject,
        publisher=None,
        published_year=None,
        isbn=isbn,
        series=None,
        series_index=None,
        tags=tuple(tags[:50]),
        cover=_cover(reader, " ".join(pages[0]) if pages else ""),
    )
