"""Golden snapshots of the chapter list produced for each fixture EPUB."""

from collections.abc import Callable

import pytest

from app.ingest import Block, ParsedBook, parse_epub
from tests.fixtures import build_epubs as fx

ChapterRow = tuple[int, str, str | None, str, int]  # idx, title, group_title, source_href, chars


def rows(book: ParsedBook) -> list[ChapterRow]:
    return [(c.idx, c.title, c.group_title, c.source_href, c.char_count) for c in book.chapters]


def texts(book: ParsedBook) -> list[list[tuple[str, str]]]:
    return [[(b.kind, b.text) for b in c.blocks] for c in book.chapters]


GOLDEN_ROWS: dict[str, tuple[Callable[[], bytes], list[ChapterRow]]] = {
    "epub2_ncx": (
        fx.epub2_ncx,
        [
            (0, "Chương 1: Khởi đầu", None, "Text/ch01.xhtml", 92),
            (1, "Chương 2: Bến sông", None, "Text/ch02.xhtml", 49),
            (2, "Chương 3: Trở về", None, "Text/ch03.xhtml", 67),
        ],
    ),
    "epub3_nav": (
        fx.epub3_nav,
        [
            (0, "Một", None, "Text/ch01.xhtml", 24),
            (1, "Hai", None, "Text/ch02.xhtml", 20),
        ],
    ),
    "epub3_nested_parts": (
        fx.epub3_nested_parts,
        [
            (0, "Chương 1", "Phần I: Mùa xuân", "Text/ch01.xhtml", 42),
            (1, "Chương 2", "Phần I: Mùa xuân", "Text/ch02.xhtml", 23),
            (2, "Chương 3", "Quyển 1", "Text/ch03.xhtml", 30),
            (3, "Lời kết", None, "Text/epilogue.xhtml", 11),
        ],
    ),
    "epub2_anchors_one_file": (
        fx.epub2_anchors_one_file,
        [
            (0, "Chương 1", None, "Text/all.xhtml#c1", 17),
            (1, "Chương 2", None, "Text/all.xhtml#c2", 36),
            (2, "Chương 3", None, "Text/all.xhtml#c3", 23),
            (3, "Chương 4", None, "Text/all.xhtml#c4", 24),
        ],
    ),
    "epub3_chapter_spans_files": (
        fx.epub3_chapter_spans_files,
        [
            (0, "Chương 1", None, "Text/ch1a.xhtml", 48),
            (1, "Chương 2", None, "Text/ch2.xhtml#c2", 21),
            (2, "Phụ lục", None, "Text/appendix.xhtml", 20),
        ],
    ),
    "epub2_no_toc": (
        fx.epub2_no_toc,
        [
            (0, "Lời giới thiệu", None, "Text/intro.xhtml", 28),
            (1, "Truyện ngắn", None, "Text/story.xhtml", 18),
            (2, "Chương 3", None, "Text/end.xhtml", 11),
        ],
    ),
    "epub3_footnotes_numbers": (
        fx.epub3_footnotes_numbers,
        [(0, "Chương 1", None, "Text/ch01.xhtml", 249)],
    ),
}


@pytest.mark.parametrize("name", sorted(GOLDEN_ROWS))
def test_chapter_list_golden(name: str) -> None:
    build, expected = GOLDEN_ROWS[name]
    assert rows(parse_epub(build())) == expected


def test_epub2_ncx_blocks_and_front_matter_dropped() -> None:
    book = parse_epub(fx.epub2_ncx())
    assert texts(book)[0] == [
        ("heading", "Chương 1: Khởi đầu"),
        ("paragraph", "Sáng sớm, làng quê còn chìm trong sương."),
        ("paragraph", "Con đường đất đỏ dẫn ra cánh đồng."),
    ]
    # The title page precedes the first TOC entry: it belongs to no chapter.
    all_text = [b.text for c in book.chapters for b in c.blocks]
    assert "Trang tên sách." not in all_text


def test_nav_is_preferred_over_ncx_and_landmarks() -> None:
    titles = [c.title for c in parse_epub(fx.epub3_nav()).chapters]
    assert titles == ["Một", "Hai"]


def test_parent_entry_content_is_prepended_to_first_child() -> None:
    book = parse_epub(fx.epub3_nested_parts())
    assert texts(book) == [
        [
            ("heading", "Phần I"),
            ("paragraph", "Mùa xuân đến rồi."),
            ("heading", "Chương 1"),
            ("paragraph", "Hoa đào nở."),
        ],
        [("heading", "Chương 2"), ("paragraph", "Chim én bay về.")],
        [("heading", "Quyển 1"), ("heading", "Chương 3"), ("paragraph", "Ve kêu râm ran.")],
        [("heading", "Lời kết"), ("paragraph", "Hết.")],
    ]


def test_several_chapters_in_one_file_split_by_anchors() -> None:
    book = parse_epub(fx.epub2_anchors_one_file())
    assert texts(book) == [
        # Text before the first anchor ("Lời nói đầu…") is not part of any chapter.
        [("heading", "Chương 1"), ("paragraph", "Đoạn một.")],
        [
            ("heading", "Chương 2"),
            ("paragraph", "Đoạn hai."),
            ("paragraph", "Đoạn hai tiếp theo."),
        ],
        [("heading", "Chương 3"), ("paragraph", "Cuối chương ba.")],
        # An anchor in the middle of a paragraph splits it.
        [("paragraph", "Đầu chương bốn."), ("paragraph", "Đoạn bốn.")],
    ]


def test_chapter_spans_files_and_skips_non_linear_documents() -> None:
    book = parse_epub(fx.epub3_chapter_spans_files())
    assert texts(book) == [
        [
            ("heading", "Chương 1"),
            ("paragraph", "Phần đầu."),
            ("paragraph", "Phần giữa."),
            # notes.xhtml is linear="no" and not in the TOC: skipped.
            ("paragraph", "Phần cuối chương một."),
        ],
        [("heading", "Chương 2"), ("paragraph", "Nội dung hai.")],
        # linear="no" but pointed to by the TOC: it is a chapter.
        [("heading", "Phụ lục"), ("paragraph", "Bảng tra cứu.")],
    ]


def test_no_toc_uses_linear_spine_documents() -> None:
    book = parse_epub(fx.epub2_no_toc())
    hrefs = [c.source_href for c in book.chapters]
    assert "Text/notes.xhtml" not in hrefs  # linear="no"
    assert "Text/cover.xhtml" not in hrefs  # no text
    # A <title> repeated across documents ("Sách mẫu") is not used as a chapter title.
    assert [c.title for c in book.chapters] == ["Lời giới thiệu", "Truyện ngắn", "Chương 3"]


def test_footnotes_images_and_scripts_are_dropped() -> None:
    book = parse_epub(fx.epub3_footnotes_numbers())
    assert book.chapters[0].blocks == (
        Block("heading", "Chương 1"),
        Block("paragraph", "Ngày 2/9/1945, lúc 14h30, có 1.000.000 người tham dự."),
        Block("paragraph", "Giá vé là 50.000đ, tăng 12,5% so với năm 2020."),
        Block("paragraph", "Ông nói: “Tôi đến TP. HCM lúc 7:15”."),
        Block("paragraph", "Thơ:"),
        Block("paragraph", "Dòng một"),
        Block("paragraph", "Dòng hai"),
        Block("paragraph", "Khoảng trắng thừa và xuống dòng."),
        Block("paragraph", "Mục một"),
        Block("paragraph", "Mục hai"),
        Block("paragraph", "Trích dẫn."),
        Block("paragraph", "Tiếng Việt được chuẩn hoá NFC."),
    )


def test_text_is_nfc() -> None:
    import unicodedata

    book = parse_epub(fx.epub3_footnotes_numbers())
    for block in book.chapters[0].blocks:
        assert unicodedata.is_normalized("NFC", block.text)


def test_empty_nav_falls_back_to_ncx() -> None:
    files: dict[str, str | bytes] = {
        "OEBPS/nav.xhtml": fx.nav_doc("<ol></ol>"),
        "OEBPS/toc.ncx": fx.ncx_doc(fx.nav_point("n1", "Từ NCX", "Text/ch01.xhtml")),
        "OEBPS/Text/ch01.xhtml": fx.xhtml("<p>Nội dung.</p>"),
    }
    items = [
        fx.Item("nav", "nav.xhtml", properties="nav"),
        fx.Item("ncx", "toc.ncx", fx.NCX_MEDIA),
        fx.Item("ch01", "Text/ch01.xhtml"),
    ]
    files["OEBPS/content.opf"] = fx.opf(
        metadata=fx.simple_metadata(), items=items, spine=[fx.Ref("ch01")], toc_id="ncx"
    )
    book = parse_epub(fx.build_epub(files))
    assert rows(book) == [(0, "Từ NCX", None, "Text/ch01.xhtml", 9)]


def test_missing_fragment_falls_back_to_start_of_file_and_ncx_without_titles() -> None:
    points = "\n".join(
        [
            fx.nav_point("n1", "", "Text/a.xhtml#khong-ton-tai"),
            fx.nav_point("n2", "Hai", "Text/b.xhtml"),
        ]
    )
    files: dict[str, str | bytes] = {
        "OEBPS/toc.ncx": fx.ncx_doc(points),
        "OEBPS/Text/a.xhtml": fx.xhtml("<p>Một.</p>"),
        "OEBPS/Text/b.xhtml": fx.xhtml("<p>Hai.</p>"),
    }
    items = [
        fx.Item("ncx", "toc.ncx", fx.NCX_MEDIA),
        fx.Item("a", "Text/a.xhtml"),
        fx.Item("b", "Text/b.xhtml"),
    ]
    files["OEBPS/content.opf"] = fx.opf(
        metadata=fx.simple_metadata(),
        items=items,
        spine=[fx.Ref("a"), fx.Ref("b")],
        version="2.0",
        toc_id="ncx",
    )
    book = parse_epub(fx.build_epub(files))
    assert rows(book) == [
        (0, "Chương 1", None, "Text/a.xhtml#khong-ton-tai", 4),
        (1, "Hai", None, "Text/b.xhtml", 4),
    ]


def test_opf_at_zip_root_and_percent_encoded_hrefs() -> None:
    toc_ol = '<ol><li><a href="Ch%C6%B0%C6%A1ng%201.xhtml">Một</a></li></ol>'
    files: dict[str, str | bytes] = {
        "nav.xhtml": fx.nav_doc(toc_ol),
        "Chương 1.xhtml": fx.xhtml("<p>Xin chào.</p>"),
    }
    items = [
        fx.Item("nav", "nav.xhtml", properties="nav"),
        fx.Item("c1", "Ch%C6%B0%C6%A1ng%201.xhtml"),
    ]
    files["content.opf"] = fx.opf(metadata=fx.simple_metadata(), items=items, spine=[fx.Ref("c1")])
    book = parse_epub(fx.build_epub(files, opf_path="content.opf"))
    assert rows(book) == [(0, "Một", None, "Chương 1.xhtml", 9)]
