"""Hostile PDFs and TXT files against the parsers (M3.3; no Docker needed).

As for EPUBs: every input ends in a clean ``IngestError`` (with a stable code) or a harmless
parse, within bounded CPU time and memory, never any other exception.
"""

import zlib
from collections.abc import Callable

import pytest

from app.ingest import IngestError, ParsedBook, parse_pdf, parse_txt
from app.ingest import pdf as pdf_module
from app.ingest import txt as txt_module
from tests.fixtures.build_pdfs import _Objects, build_pdf, prose_lines, refs
from tests.security.conftest import measure

pytestmark = pytest.mark.security

MB = 1024 * 1024
CPU_BUDGET_S = 30
MEMORY_BUDGET = 200 * MB


def parse(data: bytes) -> ParsedBook | IngestError:
    try:
        return parse_pdf(data, filename="hostile.pdf")
    except IngestError as exc:
        return exc


def assert_error(result: ParsedBook | BaseException, *codes: str) -> None:
    assert isinstance(result, IngestError), f"expected IngestError, got {result!r}"
    assert result.code in codes, result.code


FONT = "/Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >>"


def hostile_pdf(
    content_streams: Callable[[_Objects], list[int]],
    *,
    pages: int = 1,
    extra_resources: Callable[[_Objects], str] = lambda _: "",
    catalog_extra: Callable[[_Objects, int], str] = lambda _o, _p: "",
) -> bytes:
    """One or more pages sharing the content streams ``content_streams`` creates."""
    objs = _Objects()
    catalog, pages_obj = objs.reserve(), objs.reserve()
    contents = content_streams(objs)
    resources = f"<< {FONT} {extra_resources(objs)} >>"
    kids = [
        objs.add(
            f"<< /Type /Page /Parent {pages_obj} 0 R /MediaBox [0 0 595 842]"
            f" /Contents [{refs(contents)}] /Resources {resources} >>".encode()
        )
        for _ in range(pages)
    ]
    objs.set(pages_obj, f"<< /Type /Pages /Count {pages} /Kids [{refs(kids)}] >>".encode())
    extra = catalog_extra(objs, kids[0])
    objs.set(catalog, f"<< /Type /Catalog /Pages {pages_obj} 0 R {extra} >>".encode())
    return objs.serialize(catalog)


def text_ops(lines: int = 40) -> bytes:
    return b"BT /F1 12 Tf 50 800 Td 14 TL " + b"(Hello world, a line of text.) ' " * lines + b"ET"


def flate_of_zeros(size: int) -> bytes:
    """``size`` bytes of spaces, flate-compressed (~1000:1) without building them in memory."""
    comp = zlib.compressobj(9)
    chunk = b" " * MB
    out = bytearray()
    for _ in range(size // MB):
        out += comp.compress(chunk)
    return bytes(out + comp.flush())


# ---- decompression bombs and amplification ---------------------------------------------------


def test_flate_bomb_content_stream_is_refused() -> None:
    bomb = flate_of_zeros(64 * MB)  # ~64 KB on disk

    def streams(objs: _Objects) -> list[int]:
        return [objs.stream(bomb, compress=False, extra=b" /Filter /FlateDecode")]

    result, usage = measure(lambda: parse(hostile_pdf(streams)))
    assert_error(result, "book_too_long", "pdf_invalid")
    assert usage.seconds < CPU_BUDGET_S
    assert usage.peak_bytes < MEMORY_BUDGET


def test_one_stream_repeated_in_a_page_is_budgeted() -> None:
    """A /Contents array naming one 4 MB stream 100 times would make pypdf concatenate
    400 MB; the per-page budget counts every reference."""
    body = text_ops(1) + b" " * (4 * MB)

    def streams(objs: _Objects) -> list[int]:
        return [objs.stream(body)] * 100

    result, usage = measure(lambda: parse(hostile_pdf(streams)))
    assert_error(result, "book_too_long")
    assert usage.seconds < CPU_BUDGET_S
    assert usage.peak_bytes < MEMORY_BUDGET


def test_pages_sharing_a_stream_hit_the_document_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_module, "MAX_PDF_TOTAL_CONTENT_BYTES", 8 * MB)
    body = text_ops(40) + b" " * MB

    def streams(objs: _Objects) -> list[int]:
        return [objs.stream(body)]

    assert_error(parse(hostile_pdf(streams, pages=20)), "book_too_long")


def test_form_xobject_invoked_thousands_of_times_is_bounded() -> None:
    def resources(objs: _Objects) -> str:
        form = objs.stream(text_ops(5), extra=b" /Type /XObject /Subtype /Form /BBox [0 0 595 842]")
        return f"/XObject << /X1 {form} 0 R >>"

    def streams(objs: _Objects) -> list[int]:
        return [objs.stream(b"/X1 Do " * 50_000)]

    result, usage = measure(
        lambda: parse(hostile_pdf(streams, pages=3, extra_resources=resources)), memory=False
    )
    assert isinstance(result, ParsedBook | IngestError)
    assert usage.seconds < CPU_BUDGET_S


def test_too_many_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_module, "MAX_PDF_PAGES", 10)

    def streams(objs: _Objects) -> list[int]:
        return [objs.stream(text_ops())]

    assert_error(parse(hostile_pdf(streams, pages=11)), "book_too_long")
    assert isinstance(parse(hostile_pdf(streams, pages=10)), ParsedBook)


def test_extraction_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_module, "PDF_PARSE_TIMEOUT_S", -1.0)
    assert_error(parse(build_pdf([prose_lines(5)] * 3)), "pdf_timeout")


def test_operator_flood_hits_the_deadline_inside_a_page(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(range(1_000_000))
    monkeypatch.setattr(pdf_module.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(pdf_module, "PDF_PARSE_TIMEOUT_S", 3.0)

    def streams(objs: _Objects) -> list[int]:
        return [objs.stream(b"BT " + b"1 0 0 1 50 50 Tm " * 20_000 + b"ET")]

    assert_error(parse(hostile_pdf(streams)), "pdf_timeout")


def test_book_text_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_module, "MAX_BOOK_TEXT_CHARS", 1000)
    assert_error(parse(build_pdf([prose_lines(10)] * 5)), "book_too_long")


# ---- malformed structure ---------------------------------------------------------------------


def test_cyclic_outline_and_page_tree_fail_cleanly() -> None:
    def streams(objs: _Objects) -> list[int]:
        return [objs.stream(text_ops())]

    def cyclic_outline(objs: _Objects, page: int) -> str:
        outlines, item = objs.reserve(), objs.reserve()
        objs.set(
            item,
            f"<< /Title (Loop) /Parent {outlines} 0 R /Next {item} 0 R /First {item} 0 R"
            f" /Last {item} 0 R /Dest [{page} 0 R /Fit] >>".encode(),
        )
        objs.set(outlines, f"<< /Type /Outlines /First {item} 0 R /Last {item} 0 R >>".encode())
        return f"/Outlines {outlines} 0 R"

    result, usage = measure(
        lambda: parse(hostile_pdf(streams, catalog_extra=cyclic_outline)), memory=False
    )
    assert isinstance(result, ParsedBook | IngestError)
    assert usage.seconds < CPU_BUDGET_S

    objs = _Objects()
    catalog, pages = objs.reserve(), objs.reserve()
    objs.set(pages, f"<< /Type /Pages /Count 1 /Kids [{pages} 0 R] >>".encode())
    objs.set(catalog, f"<< /Type /Catalog /Pages {pages} 0 R >>".encode())
    assert_error(parse(objs.serialize(catalog)), "pdf_invalid", "pdf_no_text_layer")


def test_truncated_and_corrupted_files_never_raise_anything_else() -> None:
    good = build_pdf(
        [prose_lines(5)] * 3, info={"/Title": "x"}, user_password="", owner_password="o"
    )
    for cut in range(16, len(good), max(1, len(good) // 60)):
        assert isinstance(parse(good[:cut]), ParsedBook | IngestError)
    flipped = bytearray(good)
    for i in range(200, len(flipped), 97):
        flipped[i] ^= 0x5A
    assert isinstance(parse(bytes(flipped)), ParsedBook | IngestError)


def test_garbage_encryption_dictionary() -> None:
    objs = _Objects()
    catalog, pages = objs.reserve(), objs.reserve()
    objs.set(pages, b"<< /Type /Pages /Count 0 /Kids [] >>")
    objs.set(catalog, f"<< /Type /Catalog /Pages {pages} 0 R >>".encode())
    data = objs.serialize(catalog).replace(
        b"/Root", b"/Encrypt << /Filter /Bogus /V 99 /R 99 >> /ID [<00><00>] /Root"
    )
    assert_error(parse(data), "pdf_encrypted", "pdf_invalid")


# ---- TXT -------------------------------------------------------------------------------------


def parse_text(data: bytes) -> ParsedBook | IngestError:
    try:
        return parse_txt(data, filename="hostile.txt")
    except IngestError as exc:
        return exc


def test_huge_txt_is_refused_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(txt_module, "MAX_TXT_BYTES", MB)
    assert_error(parse_text(b"a" * (MB + 1)), "book_too_long")


def test_single_giant_line_is_split_in_bounded_time() -> None:
    data = ("chữ " * 1_000_000).encode() + b"x" * 200_000  # one 4 MB line, then no spaces
    result, usage = measure(lambda: parse_text(data), memory=False)
    assert isinstance(result, ParsedBook)
    assert all(len(b.text) <= 4000 for c in result.chapters for b in c.blocks)
    assert usage.seconds < CPU_BUDGET_S


def test_millions_of_lines_hit_the_block_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ingest.chapterize.MAX_BOOK_BLOCKS", 10_000)
    data = ("Chương 1\nMột câu.\n" * 20_000).encode()
    result, usage = measure(lambda: parse_text(data), memory=False)
    assert_error(result, "book_too_long")
    assert usage.seconds < CPU_BUDGET_S


def test_heading_regexes_are_linear_on_adversarial_lines() -> None:
    lines = [
        "Chương " + "một " * 30 + "!",
        "Phần " + "- " * 49,
        "CHƯƠNG " + "I" * 90,
        "*" * 99 + "a",
        "ISBN " + "9-" * 2000,
        " " * 99 + "Chương",
    ]
    data = "\n\n".join(lines * 2000).encode()
    result, usage = measure(lambda: parse_text(data), memory=False)
    assert isinstance(result, ParsedBook | IngestError)
    assert usage.seconds < CPU_BUDGET_S


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe" + b"\x00\xd8" * 1000,  # UTF-16 with lone surrogates
        b"\xef\xbb\xbf" + b"\xc3" * 1000,  # UTF-8 BOM then invalid bytes
        bytes(range(0x80, 0x100)) * 400,  # every high byte (cp1258)
        "Chương 1\n\x00\x07\x1b[31mđỏ\x1b[0m\u202enội dung\n".encode("utf-16"),
    ],
    ids=["lone-surrogates", "bad-utf8-after-bom", "high-bytes", "controls"],
)
def test_odd_encodings_never_raise_anything_else(data: bytes) -> None:
    result = parse_text(data)
    assert isinstance(result, ParsedBook | IngestError)
    if isinstance(result, ParsedBook):
        text = "".join(b.text for c in result.chapters for b in c.blocks)
        assert "\x00" not in text and "\x1b" not in text and "\u202e" not in text
