"""Front/back matter detection: the review screen's default chapter selection."""

import pytest

from app.ingest import parse_epub
from app.ingest.matter import SHORT_CHARS, default_selection, is_front_back_matter
from tests.fixtures.build_epubs import (
    NCX_MEDIA,
    Item,
    Ref,
    build_epub,
    nav_point,
    ncx_doc,
    opf,
    simple_metadata,
    xhtml,
)

LONG = "Sáng sớm, làng quê còn chìm trong sương mù dày đặc. " * 20  # ~1,000 chars


@pytest.mark.parametrize(
    "title",
    [
        "Bìa",
        "Bìa trong",
        "BÌA TRONG",
        "Trang bìa",
        "Cover",
        "Title Page",
        "Trang tên sách",
        "Mục lục",
        "MỤC LỤC:",
        "Table of Contents",
        "Contents",
        "Giới thiệu",
        "Lời giới thiệu",
        "About this ebook",
        "About this digital edition",
        "Copyright",
        "Copyright © 2020 Nhà xuất bản Trẻ",
        "Bản quyền",
        "Thông tin xuất bản",
        "Colophon",
        "Imprint",
        "Uncopyright",
        "License",
        "THE FULL PROJECT GUTENBERG LICENSE",
        "End of the Project Gutenberg EBook of Truyện Kiều",
        "Giấy phép Creative Commons",
    ],
)
def test_front_back_matter_titles(title: str) -> None:
    # Wherever it is and however long it is.
    assert is_front_back_matter(title, char_count=5000, idx=3, count=10)


@pytest.mark.parametrize(
    "title",
    [
        "Chương 1: Khởi đầu",
        "Bìa rừng",  # a real chapter: "the edge of the forest"
        "Coverage of the war",
        "Giới thiệu về làng Đông",  # a real chapter about the village, not the ebook
        "Lời tựa",
        "Lời nói đầu",
        "Preface",
        "Phần thứ nhất",
        "Licensed to kill",
        "Mục đích",
    ],
)
def test_ordinary_chapter_titles(title: str) -> None:
    assert not is_front_back_matter(title, char_count=5000, idx=3, count=10)


def test_short_chapters_only_at_the_edges() -> None:
    short = SHORT_CHARS - 1
    assert is_front_back_matter("Truyện Kiều", char_count=short, idx=0, count=10)  # title page
    assert is_front_back_matter("Hết", char_count=short, idx=9, count=10)
    assert is_front_back_matter("", char_count=0, idx=0, count=10)  # image-only cover
    # A part divider or a short poem in the middle stays.
    assert not is_front_back_matter("Phần II", char_count=short, idx=4, count=10)
    assert not is_front_back_matter("Truyện Kiều", char_count=SHORT_CHARS, idx=0, count=10)
    assert not is_front_back_matter("Một", char_count=None, idx=0, count=10)


def test_selection_never_starts_empty() -> None:
    assert default_selection([("Một", 20), ("Hai", 20)]) == [True, True]
    assert default_selection([("Bìa", 0), ("Mục lục", 300)]) == [True, True]
    assert default_selection([]) == []


def _book(chapters: list[tuple[str, str]]) -> bytes:
    """An EPUB 2 whose TOC lists ``chapters`` (title, body HTML) in order."""
    files: dict[str, str | bytes] = {}
    items = [Item("ncx", "toc.ncx", NCX_MEDIA)]
    spine: list[Ref] = []
    points = []
    for i, (title, body) in enumerate(chapters):
        href = f"Text/c{i}.xhtml"
        files[f"OEBPS/{href}"] = xhtml(body, title)
        items.append(Item(f"c{i}", href))
        spine.append(Ref(f"c{i}"))
        points.append(nav_point(f"np{i}", title, href))
    files["OEBPS/toc.ncx"] = ncx_doc("\n".join(points))
    files["OEBPS/content.opf"] = opf(
        metadata=simple_metadata(), items=items, spine=spine, version="2.0", toc_id="ncx"
    )
    return build_epub(files)


def _selection(data: bytes) -> list[tuple[str, bool]]:
    chapters = parse_epub(data).chapters
    selected = default_selection([(c.title, c.char_count) for c in chapters])
    return [(c.title, s) for c, s in zip(chapters, selected, strict=True)]


def test_wikisource_style_export() -> None:
    """WS Export: "Bìa trong" title page first, "Giới thiệu" (contributors, licence) last."""
    data = _book(
        [
            ("Bìa trong", "<h1>Truyện mẫu</h1><p>Nguyễn Văn A</p><p>Hà Nội, 1930</p>"),
            ("Hồi thứ nhất", f"<h1>Hồi thứ nhất</h1><p>{LONG}</p>"),
            ("Bìa rừng", f"<h1>Bìa rừng</h1><p>{LONG}</p>"),
            ("Hồi thứ hai", f"<h1>Hồi thứ hai</h1><p>{LONG}</p>"),
            (
                "Giới thiệu",
                "<h1>Giới thiệu</h1><p>Sách điện tử này được xuất từ Wikisource tiếng Việt. "
                "Người đóng góp: Tranminh360, ~2026-59274-63. Giấy phép Creative Commons "
                f"CC BY-SA 4.0. https://vi.wikisource.org/wiki/</p><p>{LONG}</p>",
            ),
        ]
    )
    assert _selection(data) == [
        ("Bìa trong", False),
        ("Hồi thứ nhất", True),
        ("Bìa rừng", True),
        ("Hồi thứ hai", True),
        ("Giới thiệu", False),
    ]


def test_gutenberg_and_standard_ebooks_style() -> None:
    data = _book(
        [
            ("Cover", '<p><img src="cover.jpg" alt=""/></p>'),
            ("Title Page", "<h1>A Sample Book</h1><p>by Someone</p>"),
            ("Contents", "<ul><li>Chapter I</li><li>Chapter II</li></ul>"),
            ("Chapter I", f"<h1>Chapter I</h1><p>{LONG}</p>"),
            ("Chapter II", f"<h1>Chapter II</h1><p>{LONG}</p>"),
            ("Colophon", f"<p>{LONG}</p>"),
            ("Uncopyright", f"<p>{LONG}</p>"),
            ("THE FULL PROJECT GUTENBERG LICENSE", f"<p>{LONG * 10}</p>"),
        ]
    )
    # The image-only cover has no text: the parser drops it (or it would be deselected too).
    assert [(t, s) for t, s in _selection(data) if t != "Cover"] == [
        ("Title Page", False),
        ("Contents", False),
        ("Chapter I", True),
        ("Chapter II", True),
        ("Colophon", False),
        ("Uncopyright", False),
        ("THE FULL PROJECT GUTENBERG LICENSE", False),
    ]
