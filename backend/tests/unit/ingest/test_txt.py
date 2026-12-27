"""TXT ingest: decoding, paragraphs, chapter headings, title page (M3.3)."""

import unicodedata

import pytest

from app.ingest import IngestError, parse_book_file, parse_txt, sniff_format
from app.ingest.chapterize import CHUNK_TARGET_CHARS, classify, split_long_paragraph
from app.ingest.txt import decode_text
from tests.fixtures.build_pdfs import LOREM_VI, cp1258_bytes, prose_lines

BODY = f"{LOREM_VI}\n\n{LOREM_VI}\n"
BOOK = (
    "ĐỒI GIÓ HÚ\n\nTác giả: Emily Brontë\n\n"
    "Mục lục\nChương 1 ........ 3\nChương 2 ........ 9\n\n"
    f"CHƯƠNG 1\nNGÀY ĐẦU TIÊN\n\n{BODY}\n* * *\n\n{BODY}\n"
    f"Phần II\n\nLời dẫn của phần hai.\n\nChương 2: Trở về\n\n{BODY}"
)


def _encodings() -> list[tuple[str, bytes]]:
    return [
        ("utf-8", BOOK.encode()),
        ("utf-8-bom", b"\xef\xbb\xbf" + BOOK.encode()),
        ("utf-16", BOOK.encode("utf-16")),
        ("utf-16-le-no-bom", BOOK.encode("utf-16-le")),
        ("utf-16-be-no-bom", BOOK.encode("utf-16-be")),
        ("utf-32", BOOK.encode("utf-32")),
        ("cp1258", cp1258_bytes(BOOK)),
        ("crlf", BOOK.replace("\n", "\r\n").encode()),
        ("decomposed", unicodedata.normalize("NFD", BOOK).encode()),
    ]


@pytest.mark.parametrize(("name", "data"), _encodings(), ids=[n for n, _ in _encodings()])
def test_encodings_and_structure(name: str, data: bytes) -> None:
    assert sniff_format(data) == "txt"
    book = parse_txt(data, filename="x.txt")
    meta = book.metadata
    assert (meta.title, meta.authors, meta.language) == ("ĐỒI GIÓ HÚ", ("Emily Brontë",), "vi")
    assert [(c.title, c.group_title) for c in book.chapters] == [
        ("CHƯƠNG 1: NGÀY ĐẦU TIÊN", None),
        ("Chương 2: Trở về", "Phần II"),
    ]
    first, second = book.chapters
    assert first.source_href == "#line=9"
    assert [b.kind for b in first.blocks] == ["heading", "heading"] + ["paragraph"] * 4
    assert first.blocks[2].text == LOREM_VI  # NFC, the separator line is not read
    assert [(b.kind, b.text) for b in second.blocks[:3]] == [
        ("heading", "Phần II"),
        ("paragraph", "Lời dẫn của phần hai."),
        ("heading", "Chương 2: Trở về"),
    ]


def test_decode_prefers_utf8_then_cp1258() -> None:
    assert decode_text("Tiếng Việt".encode()) == "Tiếng Việt"
    decoded = decode_text(cp1258_bytes("Tiếng Việt"))
    assert unicodedata.normalize("NFC", decoded) == "Tiếng Việt"


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        ("Chương 1", "chapter"),
        ("CHƯƠNG XII", "chapter"),
        ("Chương mười hai: Mưa", "chapter"),
        ("Hồi thứ ba", "chapter"),
        ("Chapter 7 - The Storm", "chapter"),
        ("Lời mở đầu", "chapter"),
        ("Vĩ thanh", "chapter"),
        ("Phần I", "group"),
        ("QUYỂN 2", "group"),
        ("Part One", "group"),
        ("***", "separator"),
        ("* * *", "separator"),
        ("Chương 1 .......... 5", "text"),
        ("Phần lớn người dân ở đây làm ruộng.", "text"),
        ("Chương trình học rất nặng,", "text"),
        ("Tập dượt mỗi ngày", "text"),
    ],
)
def test_heading_classification(line: str, kind: str) -> None:
    assert classify(line) == kind


def test_roman_numeral_lines_are_headings_only_when_repeated() -> None:
    text = f"I\n\n{BODY}\nII\n\n{BODY}\nIII\n\n{BODY}"
    assert [c.title for c in parse_txt(text.encode()).chapters] == ["I", "II", "III"]
    single = f"Mở đầu câu chuyện là một ngày.\n\nI\n\n{BODY}"
    assert [c.title for c in parse_txt(single.encode()).chapters] == ["Phần 1"]


def test_separators_split_when_there_are_no_headings() -> None:
    text = f"{BODY}\n***\n\n{BODY}\n***\n\n{BODY}"
    book = parse_txt(text.encode(), filename="Truyện ngắn.txt")
    assert [c.title for c in book.chapters] == ["Chương 1", "Chương 2", "Chương 3"]
    assert book.metadata.title == "Truyện ngắn"  # the first line is prose, not a title


def test_fixed_size_chunks_without_structure() -> None:
    paragraph = LOREM_VI * 10
    count = CHUNK_TARGET_CHARS * 3 // len(paragraph) + 1
    text = "\n\n".join([paragraph] * count)
    book = parse_txt(text.encode(), filename="khong-ten.txt")
    assert [c.title for c in book.chapters] == ["Phần 1", "Phần 2", "Phần 3"]
    assert all(b.kind == "paragraph" for c in book.chapters for b in c.blocks)


def test_hard_wrapped_text_is_joined_and_dehyphenated() -> None:
    lines = prose_lines(4, width=60)
    wrapped = "\n".join(lines[:-2] + [lines[-2] + " meta-", "physics ends here."])
    text = f"Chapter 1\n\n{wrapped}\n\n{wrapped}\n"
    [chapter] = parse_txt(text.encode()).chapters
    paragraphs = [b.text for b in chapter.blocks if b.kind == "paragraph"]
    assert len(paragraphs) == 2
    assert paragraphs[0].endswith("metaphysics ends here.")
    assert "\n" not in paragraphs[0]


def test_one_paragraph_per_line_is_kept() -> None:
    dialogue = "\n".join(["— Anh đi đâu?", "— Tôi về nhà, trời sắp mưa rồi.", "— Ừ.", LOREM_VI] * 3)
    [chapter] = parse_txt(f"Chương 1\n{dialogue}\n".encode()).chapters
    assert len([b for b in chapter.blocks if b.kind == "paragraph"]) == 12


def test_long_front_matter_becomes_a_chapter() -> None:
    preface = "\n\n".join([LOREM_VI] * 15)
    book = parse_txt(f"{preface}\n\nChương 1\n\n{BODY}".encode())
    assert [c.title for c in book.chapters] == ["Mở đầu", "Chương 1"]


def test_isbn_and_author_by_line() -> None:
    text = f"Số đỏ\nVũ Trọng Phụng\nISBN 978-604-1-00000-0\n\n{BODY}"
    meta = parse_txt(text.encode()).metadata
    assert meta.title == "Số đỏ"
    assert meta.isbn is None  # invalid checksum
    valid = text.replace("978-604-1-00000-0", "978-0-306-40615-7")
    assert parse_txt(valid.encode()).metadata.isbn == "9780306406157"


def test_empty_or_blank_text_fails() -> None:
    for data in (b"   \n\n\t\n", b"* * *\n\n***\n"):
        with pytest.raises(IngestError) as exc:
            parse_txt(data)
        assert exc.value.code == "no_text"


def test_split_long_paragraph() -> None:
    text = " ".join(["Câu này dài vừa phải."] * 400)
    pieces = split_long_paragraph(text, limit=500)
    assert all(len(p) <= 500 for p in pieces)
    assert " ".join(pieces) == text
    no_spaces = "x" * 1200
    assert split_long_paragraph(no_spaces, limit=500) == ["x" * 500, "x" * 500, "x" * 200]


def test_parse_book_file_checks_the_declared_format() -> None:
    with pytest.raises(IngestError) as exc:
        parse_book_file(BOOK.encode(), expected="epub")
    assert exc.value.code == "format_mismatch"
    with pytest.raises(IngestError) as exc:
        parse_book_file(b"\x00\x01\x02\x03\xff" * 10)
    assert exc.value.code == "unsupported_format"
    assert parse_book_file(BOOK.encode(), expected="txt").chapters
