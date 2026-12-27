from collections.abc import Callable

import pytest

from app.ingest import IngestError, parse_epub, sniff_format
from tests.fixtures import build_epubs as fx


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (fx.not_a_zip, "not a ZIP archive"),
        (fx.zip_not_epub, "not an EPUB"),
        (fx.epub_missing_opf, "package document"),
        (fx.epub_with_drm, "DRM"),
        (fx.epub_without_text, "no readable text"),
    ],
)
def test_invalid_books_raise_ingest_error(build: Callable[[], bytes], message: str) -> None:
    with pytest.raises(IngestError, match=message):
        parse_epub(build())


def test_wrong_mimetype_is_rejected() -> None:
    data = fx.build_epub({"OEBPS/content.opf": "<package/>"}, mimetype="application/zip")
    with pytest.raises(IngestError, match="not an EPUB"):
        parse_epub(data)


def test_missing_mimetype_but_container_is_accepted() -> None:
    files, items, spine = fx.one_chapter_files()
    files["OEBPS/content.opf"] = fx.opf(metadata=fx.simple_metadata(), items=items, spine=spine)
    book = parse_epub(fx.build_epub(files, mimetype=None))
    assert [c.title for c in book.chapters] == ["Chương 1"]


def test_font_obfuscation_is_not_drm() -> None:
    book = parse_epub(fx.epub_font_obfuscation_only())
    assert len(book.chapters) == 1


def test_sniff_format() -> None:
    assert sniff_format(fx.epub2_ncx()) == "epub"
    assert sniff_format(fx.zip_not_epub()) is None
    assert sniff_format(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n") == "pdf"
    assert sniff_format("Chương 1\nNội dung.".encode()) == "txt"
    assert sniff_format("Chương 1".encode("utf-16")) == "txt"
    assert sniff_format(b"\x00\x01\x02\xff\xfe\x00binary") is None
    assert sniff_format(b"") is None
    assert sniff_format(b"PK\x03\x04garbage") is None
    # Legacy 8-bit Vietnamese (windows-1258) and UTF-16 without BOM are text too.
    assert sniff_format("Tiếng Việt có dấu".encode("cp1258", errors="ignore") + b"\xd2") == "txt"
    assert sniff_format("Chương 1\nNội dung.".encode("utf-16-le")) == "txt"
    assert sniff_format(bytes(range(1, 32)) * 50) is None  # control characters
