"""Hostile EPUBs against the parser (no Docker needed).

Each input must end in a clean ``IngestError`` or a harmless parse: no local file read, no
network access, bounded time and memory, never any other exception (which the worker would
retry as transient, or worse, kill the process with).
"""

import io
import time
import zipfile
from collections.abc import Callable

import pytest
from PIL import Image

from app.ingest import IngestError, ParsedBook, parse_epub
from app.ingest import limits as ingest_limits
from app.ingest.html_text import html_to_blocks, normalize_text
from app.ingest.metadata import process_cover
from tests.security import epubs
from tests.security.conftest import EgressGuard, measure

pytestmark = pytest.mark.security

MB = 1024 * 1024
# Generous: the fixed code needs a few seconds at most; the unfixed behaviours took minutes to
# hours (quadratic TOC, amplification) or crashed outright.
CPU_BUDGET_S = 30


def parse(data: bytes) -> ParsedBook | BaseException:
    try:
        return parse_epub(data, filename="hostile.epub")
    except IngestError as exc:
        return exc


def all_text(book: ParsedBook | BaseException) -> str:
    if not isinstance(book, ParsedBook):
        return str(book)
    meta = book.metadata
    parts = [meta.title, *meta.authors, meta.description or "", *meta.tags]
    parts += [block.text for chapter in book.chapters for block in chapter.blocks]
    parts += [chapter.title for chapter in book.chapters]
    return "\n".join(parts)


def assert_clean_outcome(result: ParsedBook | BaseException) -> None:
    assert isinstance(result, ParsedBook | IngestError), f"unexpected {type(result).__name__}"


# ---- XXE / entity expansion ------------------------------------------------------------------


@pytest.mark.parametrize(
    "build",
    [
        lambda g: epubs.xxe_chapter(g.file_url, g.net_url),
        lambda g: epubs.xxe_chapter("file:///etc/passwd", g.net_url),
        lambda g: epubs.xxe_parameter_entity(g.net_url),
        lambda g: epubs.external_dtd(g.net_url),
        lambda g: epubs.xxe_in_opf(g.file_url, g.net_url),
        lambda g: epubs.xxe_in_container(g.file_url),
        lambda g: epubs.xxe_in_ncx(g.file_url),
    ],
    ids=[
        "chapter",
        "chapter-passwd",
        "parameter-entity",
        "external-dtd",
        "opf",
        "container",
        "ncx",
    ],
)
def test_external_entities_are_never_resolved(
    egress_guard: EgressGuard, build: Callable[[EgressGuard], bytes]
) -> None:
    data = build(egress_guard)
    with egress_guard.armed():
        result = parse(data)
    assert_clean_outcome(result)
    egress_guard.assert_clean(all_text(result))


@pytest.mark.parametrize(
    "build", [epubs.billion_laughs, epubs.billion_laughs_in_opf, epubs.quadratic_blowup]
)
def test_entity_expansion_is_bounded(build: Callable[[], bytes]) -> None:
    result, usage = measure(lambda: parse(build()))
    assert_clean_outcome(result)
    assert usage.seconds < CPU_BUDGET_S
    assert usage.peak_bytes < 200 * MB
    assert "hahahahaha" * 100 not in all_text(result)


# ---- Zip structure ---------------------------------------------------------------------------


def test_zip_bomb_entry_over_the_markup_limit_is_rejected() -> None:
    data = epubs.zip_bomb_entry(ingest_limits.MAX_MARKUP_BYTES + 1024)
    assert len(data) < 100_000  # ~1000:1
    result, usage = measure(lambda: parse(data))
    assert isinstance(result, IngestError)
    assert "too large" in str(result)
    assert usage.peak_bytes < 100 * MB


def test_markup_with_millions_of_elements_is_rejected_before_parsing() -> None:
    """Regression: a 120 KB EPUB with 5 million <p> took 60 s and 3.6 GB RSS to parse."""
    data = epubs.many_small_paragraphs(ingest_limits.MAX_MARKUP_TAGS)  # 2 "<" per element
    assert len(data) < 200_000
    result, usage = measure(lambda: parse(data))
    assert isinstance(result, IngestError)
    assert usage.seconds < CPU_BUDGET_S
    assert usage.peak_bytes < 100 * MB


def test_entry_declaring_a_huge_size_is_rejected() -> None:
    assert isinstance(parse(epubs.huge_declared_size()), IngestError)


def test_entry_lying_about_its_size_never_yields_more_than_declared() -> None:
    result = parse(epubs.lying_sizes())
    assert isinstance(result, IngestError)
    assert "damaged" in str(result)


def test_too_many_entries_is_rejected() -> None:
    result = parse(epubs.too_many_entries(20_001))
    assert isinstance(result, IngestError)
    assert "too many files" in str(result)


def test_total_decompressed_bytes_are_budgeted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Many distinct documents (each under the per-file limits) still hit the total budget."""
    monkeypatch.setattr("app.ingest.package.MAX_TOTAL_READ_BYTES", 2 * MB)
    paragraph = "<p>" + "chữ " * 50_000 + "</p>"  # ~300 KB per document
    files, items, refs = {}, [], []
    for i in range(20):
        files[f"OEBPS/c{i}.xhtml"] = epubs.xhtml(paragraph)
        items.append(epubs.Item(f"c{i}", f"c{i}.xhtml"))
        refs.append(epubs.Ref(f"c{i}"))
    text = epubs.opf(metadata=epubs.simple_metadata(), items=items, spine=refs)
    result = parse(epubs.with_opf(text, files))
    assert isinstance(result, IngestError)
    assert "uncompressed" in str(result)


@pytest.mark.parametrize("build", [epubs.repeated_spine, epubs.many_manifest_aliases])
def test_spine_repeating_one_document_reads_it_once(
    build: Callable[[int, str], bytes],
) -> None:
    """Regression: a 38 KB EPUB listing an 8 MB document 200 times in its spine took 120 s and
    2.2 GB, and produced 1.4 billion characters to synthesize."""
    paragraph = "<p>" + "lorem ipsum dolor " * 20 + "</p>"
    result, usage = measure(lambda: parse(build(200, paragraph * 2_000)), memory=False)
    assert isinstance(result, ParsedBook)
    assert len(result.chapters) == 1
    assert usage.seconds < CPU_BUDGET_S


def test_paths_outside_the_archive_are_never_followed(egress_guard: EgressGuard) -> None:
    hrefs = [
        "../../../../etc/passwd",
        "/etc/passwd",
        "..%2F..%2F..%2Fetc%2Fpasswd",
        "..\\..\\..\\etc\\passwd",
        "file:///etc/passwd",
        egress_guard.file_url,
        egress_guard.net_url,
        "//127.0.0.1/share",
        "C:\\Windows\\win.ini",
    ]
    with egress_guard.armed():
        result = parse(epubs.traversal_hrefs(hrefs))
    assert isinstance(result, ParsedBook)
    egress_guard.assert_clean(all_text(result))
    assert all_text(result).count("Nội dung thật.") == 1
    assert result.metadata.cover is None


def test_symlinks_duplicates_nested_zips_and_odd_names(egress_guard: EgressGuard) -> None:
    with egress_guard.armed():
        result = parse(epubs.special_entries())
    assert isinstance(result, ParsedBook)
    egress_guard.assert_clean(all_text(result))
    # The symlink entry is read as its stored bytes (the target path), never followed.
    text = all_text(result)
    assert "evil" not in text


# ---- Markup structure ------------------------------------------------------------------------


@pytest.mark.parametrize("well_formed", [True, False])
@pytest.mark.parametrize("tag", ["div", "span", "h2"])
def test_deeply_nested_markup_is_read_without_recursion_error(tag: str, well_formed: bool) -> None:
    """Regression: 600 nested elements raised RecursionError (retried as a transient failure)."""
    result, usage = measure(
        lambda: parse(epubs.deep_nesting(20_000, tag, well_formed)), memory=False
    )
    assert isinstance(result, ParsedBook), result
    assert "Sâu thẳm." in all_text(result)
    assert usage.seconds < CPU_BUDGET_S


def test_html_to_blocks_handles_deep_nesting() -> None:
    blocks = html_to_blocks("<div>" * 5000 + "<p>a</p><h1>b</h1>" + "</div>" * 5000)
    assert [(b.kind, b.text) for b in blocks] == [("paragraph", "a"), ("heading", "b")]


@pytest.mark.parametrize("build", [epubs.deep_toc, epubs.deep_ncx])
def test_deeply_nested_toc_fails_cleanly(build: Callable[[int], bytes]) -> None:
    result, usage = measure(lambda: parse(build(5_000)), memory=False)
    assert_clean_outcome(result)
    assert usage.seconds < CPU_BUDGET_S


def test_gigantic_single_text_node() -> None:
    result, usage = measure(lambda: parse(epubs.giant_text_node(3_000_000)))  # ~9 MB UTF-8
    assert isinstance(result, ParsedBook)
    assert usage.seconds < CPU_BUDGET_S
    assert usage.peak_bytes < 400 * MB


def test_invalid_utf8_nul_bytes_and_control_characters() -> None:
    result = parse(epubs.bad_encodings())
    assert isinstance(result, ParsedBook)
    text = all_text(result)
    # Postgres text columns cannot store NUL; other C0 controls are noise for TTS.
    assert "\x00" not in text
    assert not any(ord(ch) < 32 and ch not in "\n" for ch in text), repr(text)
    assert "café" in text


def test_normalize_text_strips_control_characters() -> None:
    assert normalize_text("a\x00b\x01c\x1b[31m\x7fd\u200be") == "abc[31mde"
    assert normalize_text("tab\there\nnew\r\nline") == "tab here new line"


@pytest.mark.parametrize("index", range(len(epubs.malformed_package_files())))
def test_malformed_opf_ncx_nav(index: int) -> None:
    assert_clean_outcome(parse(epubs.malformed_package_files()[index]))


def test_thousands_of_toc_entries_parse_in_near_linear_time() -> None:
    """Regression: chapter boundaries were O(n^2) (8k entries: 3.5 s, 200k: ~35 min).
    Quadrupling the entries must cost well under 16x the CPU time (measured: ~4x fixed,
    ~11x before the fix)."""

    def cpu(n: int) -> float:
        data = epubs.toc_entries(n)
        start = time.process_time()
        book = parse(data)
        elapsed = time.process_time() - start
        assert isinstance(book, ParsedBook) and len(book.chapters) == n
        return elapsed

    cpu(500)  # warm-up (imports, caches)
    small, large = cpu(2_000), cpu(8_000)
    assert large / small < 8, (small, large)


def test_toc_entries_pointing_at_the_same_content_cannot_amplify_text() -> None:
    """Regression: 300 TOC entries to one 7 MB document yielded 2.1 billion characters from a
    40 KB EPUB (each entry got the whole document)."""
    paragraph = "<p>" + "lorem ipsum dolor " * 20 + "</p>"
    data = epubs.toc_entries(300, same_target=True, paragraph=paragraph * 20_000)
    assert len(data) < 100_000
    result, usage = measure(lambda: parse(data), memory=False)
    assert isinstance(result, IngestError)
    assert "too long" in str(result)
    assert usage.seconds < CPU_BUDGET_S


def test_toc_amplification_of_many_short_paragraphs_is_capped() -> None:
    """Regression: 300 entries x 50,000 one-letter paragraphs stays under the character budget
    but meant 15 million segments to insert and synthesize."""
    data = epubs.toc_entries(300, same_target=True, paragraph="<p>x</p>" * 50_000)
    result, usage = measure(lambda: parse(data), memory=False)
    assert isinstance(result, IngestError)
    assert "too long" in str(result)
    assert usage.seconds < CPU_BUDGET_S


def test_book_text_budget_allows_normal_books() -> None:
    paragraph = "<p>" + "Một câu văn bình thường. " * 40 + "</p>"
    result = parse(epubs.one_chapter(epubs.xhtml(paragraph * 2_000)))  # ~2 M characters
    assert isinstance(result, ParsedBook)


# ---- Images ----------------------------------------------------------------------------------


def test_decompression_bomb_cover_is_ignored() -> None:
    """Regression: a 20 KB 13000x13000 PNG cover (below Pillow's hard limit) decoded to
    ~700 MB. Now covers above COVER_MAX_PIXELS are skipped before decoding."""
    bomb = epubs.png_bomb(13_000, 13_000)
    assert len(bomb) < 100_000
    result, usage = measure(lambda: process_cover(bomb))
    assert result is None
    assert usage.peak_bytes < 50 * MB
    book = parse(epubs.with_cover(bomb))
    assert isinstance(book, ParsedBook)
    assert book.metadata.cover is None


@pytest.mark.parametrize("fmt", ["TIFF", "BMP", "ICO", "PPM"])
def test_cover_decoders_are_limited_to_web_formats(fmt: str) -> None:
    """Exotic Pillow decoders (e.g. TIFF, see CVE-2026-137940 class of bugs) are never used."""
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, fmt)
    assert process_cover(buf.getvalue()) is None
    png = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(png, "PNG")
    assert process_cover(png.getvalue()) is not None


def test_cover_above_pillow_hard_limit_is_ignored() -> None:
    assert Image.MAX_IMAGE_PIXELS is not None
    assert process_cover(epubs.png_bomb(20_000, 20_000)) is None


@pytest.mark.parametrize(
    ("image", "href", "media_type"),
    [
        (epubs.SVG_WITH_SCRIPT, "cover.svg", "image/svg+xml"),
        (epubs.GIF_HTML_POLYGLOT, "cover.gif", "image/gif"),
        (b"<html><script>alert(1)</script></html>", "cover.jpg", "image/jpeg"),
        (b"PK\x03\x04" + b"\x00" * 100, "cover.png", "image/png"),
    ],
    ids=["svg-script", "gif-html-polyglot", "html-as-jpeg", "zip-as-png"],
)
def test_cover_is_always_re_encoded_or_dropped(image: bytes, href: str, media_type: str) -> None:
    book = parse(epubs.with_cover(image, href, media_type))
    assert isinstance(book, ParsedBook)
    cover = book.metadata.cover
    if cover is not None:
        assert cover.data.startswith(b"\xff\xd8")  # a JPEG we encoded ourselves
        assert b"<script" not in cover.data


def test_archive_is_never_extracted_to_disk(egress_guard: EgressGuard) -> None:
    """The parser works on bytes in memory: no file is opened at all."""
    data = epubs.traversal_hrefs(["../../evil.xhtml"])
    with egress_guard.armed():
        parse(data)
    egress_guard.assert_clean()
    with zipfile.ZipFile(egress_guard.sentinel.parent / "check.zip", "w"):
        pass  # sanity: the guard is disarmed again outside ``armed()``
