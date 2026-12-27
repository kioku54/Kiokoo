"""PDF ingest: text layer, headers/footers, paragraphs, outline vs. headings, metadata (M3.3)."""

import pytest

from app.ingest import IngestError, parse_book_file, parse_pdf, sniff_format
from app.ingest.pdf import clean_info_title, is_page_number, remove_running_lines
from tests.fixtures.build_pdfs import LOREM_VI, OutlineItem, build_pdf, jpeg, prose_lines

HEADER = "Đồi gió hú — Emily Brontë"


def novel_pages(chapters: int = 3, with_headings: bool = True) -> list[list[str]]:
    """Two pages per chapter: running header, chapter heading (optional), wrapped prose with a
    paragraph break, page number footer."""
    pages: list[list[str]] = []
    for n in range(1, chapters + 1):
        body = prose_lines(5)
        heading = [f"CHƯƠNG {n}", f"Tiêu đề chương {n}", ""] if with_headings else []
        pages.append([HEADER, *heading, *body, *prose_lines(2), str(len(pages) + 1)])
        pages.append([HEADER, *prose_lines(4), f"Trang {len(pages) + 1}"])
    return pages


def texts(book, idx: int) -> list[tuple[str, str]]:  # noqa: ANN001
    return [(b.kind, b.text) for b in book.chapters[idx].blocks]


def test_headings_heuristic_and_running_lines_removed() -> None:
    data = build_pdf(novel_pages(), info={"/Title": "Đồi gió hú", "/Author": "Emily Brontë"})
    assert sniff_format(data) == "pdf"
    book = parse_pdf(data, filename="x.pdf")
    assert [c.title for c in book.chapters] == [
        f"CHƯƠNG {n}: Tiêu đề chương {n}" for n in (1, 2, 3)
    ]
    assert [c.source_href for c in book.chapters] == ["#page=1", "#page=3", "#page=5"]
    all_text = " ".join(b.text for c in book.chapters for b in c.blocks)
    assert HEADER not in all_text and "Trang" not in all_text
    blocks = texts(book, 0)
    assert blocks[:2] == [("heading", "CHƯƠNG 1"), ("heading", "Tiêu đề chương 1")]
    paragraphs = [t for k, t in blocks if k == "paragraph"]
    # 5 sentences, 2 sentences (page 1), 4 sentences (page 2): a full last line on page 1
    # joins the next page's first line only if the paragraph is unfinished.
    assert paragraphs[0] == " ".join([LOREM_VI] * 5)
    assert all("  " not in p for p in paragraphs)
    meta = book.metadata
    assert (meta.title, meta.authors, meta.language) == ("Đồi gió hú", ("Emily Brontë",), "vi")


def test_outline_gives_chapters_and_groups() -> None:
    pages = novel_pages(with_headings=False)
    pages[2] = [HEADER, "Ngày trở về", *pages[2][1:]]  # chapter 2 starts with its title line
    outline = [
        OutlineItem("Phần một", 0, [OutlineItem("Mở đầu", 0), OutlineItem("Ngày trở về", 2)]),
        OutlineItem("Kết", 4),
    ]
    book = parse_pdf(build_pdf(pages, outline=outline))
    assert [(c.title, c.group_title, c.source_href) for c in book.chapters] == [
        ("Mở đầu", "Phần một", "#page=1"),
        ("Ngày trở về", "Phần một", "#page=3"),
        ("Kết", None, "#page=5"),
    ]
    assert texts(book, 1)[0] == ("heading", "Ngày trở về")
    assert texts(book, 0)[0][0] == "paragraph"


def test_outline_chapter_starting_mid_page() -> None:
    body = prose_lines(3)
    pages = [["Chương một", *body, "Chương hai", *body], [*body], [*body]]
    outline = [OutlineItem("Chương một", 0), OutlineItem("Chương hai", 0), OutlineItem("Ba", 2)]
    book = parse_pdf(build_pdf(pages, outline=outline))
    assert [c.title for c in book.chapters] == ["Chương một", "Chương hai", "Ba"]
    assert texts(book, 1)[0] == ("heading", "Chương hai")
    assert texts(book, 0)[-1][1].endswith(LOREM_VI)


def test_single_entry_outline_falls_back_to_headings() -> None:
    book = parse_pdf(build_pdf(novel_pages(), outline=[OutlineItem("Bìa", 0)]))
    assert len(book.chapters) == 3


def test_no_structure_gives_fixed_size_chunks() -> None:
    pages = [prose_lines(8) for _ in range(4)]
    book = parse_pdf(build_pdf(pages), filename="Bài viết.pdf")
    assert [c.title for c in book.chapters] == ["Phần 1"]
    assert book.metadata.title == "Bài viết"


def test_hyphenated_line_breaks_are_joined() -> None:
    lines = prose_lines(3, seed="The quick brown fox jumps over the lazy dog again and again.")
    lines[1] = lines[1] + " extra-"
    lines[2] = "ordinary " + lines[2]
    book = parse_pdf(build_pdf([["Chapter 1", *lines]] * 1))
    paragraph = texts(book, 0)[1][1]
    assert "extraordinary" in paragraph


def test_scanned_pdf_has_no_text_layer() -> None:
    data = build_pdf([[] for _ in range(5)], cover_jpeg=jpeg())
    with pytest.raises(IngestError) as exc:
        parse_pdf(data)
    assert exc.value.code == "pdf_no_text_layer"


def test_text_without_unicode_mapping_is_rejected() -> None:
    data = build_pdf(novel_pages(), to_unicode=False)
    with pytest.raises(IngestError) as exc:
        parse_pdf(data)
    assert exc.value.code == "pdf_no_text_layer"


def test_password_protected_pdf() -> None:
    data = build_pdf(novel_pages(), user_password="secret", owner_password="owner")
    with pytest.raises(IngestError) as exc:
        parse_pdf(data)
    assert exc.value.code == "pdf_encrypted"


def test_owner_password_only_pdf_is_read() -> None:
    data = build_pdf(novel_pages(), user_password="", owner_password="owner")
    assert len(parse_pdf(data).chapters) == 3


def test_metadata_from_info_lang_isbn_and_cover() -> None:
    pages = [[], *novel_pages(1), ["Bản quyền", "ISBN 978-0-306-40615-7"]]
    data = build_pdf(
        pages,
        info={
            "/Title": "Microsoft Word - Wuthering Heights.docx",
            "/Author": "Emily Brontë & Charlotte Brontë",
            "/Subject": "Tiểu thuyết",
            "/Keywords": "Anh; kinh điển, Anh",
        },
        lang="en-GB",
        cover_jpeg=jpeg(),
    )
    meta = parse_pdf(data, filename="doi-gio-hu.pdf").metadata
    assert meta.title == "doi-gio-hu"  # the info title is a producer artefact
    assert meta.authors == ("Emily Brontë", "Charlotte Brontë")
    assert meta.description == "Tiểu thuyết"
    assert meta.tags == ("Anh", "kinh điển")
    assert meta.language == "en-GB"
    assert meta.isbn == "9780306406157"
    assert meta.cover is not None and meta.cover.data[:2] == b"\xff\xd8"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Đồi gió hú", "Đồi gió hú"),
        ("Microsoft Word - Số đỏ", "Số đỏ"),
        ("untitled", None),
        ("book_final.indd", None),
        ("", None),
    ],
)
def test_clean_info_title(raw: str, expected: str | None) -> None:
    assert clean_info_title(raw) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [("12", True), ("- 12 -", True), ("Trang 5", True), ("Page 3 of 10", True), ("xiv", True)],
)
def test_page_numbers(line: str, expected: bool) -> None:
    assert is_page_number(line) is expected


def test_running_lines_keep_a_unique_chapter_heading() -> None:
    pages = [
        ["Sách hay", f"Chương {n}" if n % 3 == 0 else "Văn bản", "Văn bản thường"] for n in range(9)
    ]
    cleaned = remove_running_lines(pages)
    assert all("Sách hay" not in page for page in cleaned)
    assert cleaned[3][0] == "Chương 3"


def test_garbage_is_pdf_invalid() -> None:
    for data in (b"%PDF-1.7\n garbage", b"%PDF-1.4\n" + b"\x00" * 1000):
        with pytest.raises(IngestError) as exc:
            parse_book_file(data, expected="pdf")
        assert exc.value.code in {"pdf_invalid", "pdf_no_text_layer"}
