"""``parse_book`` for PDF and TXT sources, and their failure codes (M3.3)."""

import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import select

from app.books.resegment import resegment_book
from app.core.db import session_scope
from app.core.events import EventType
from app.core.storage import Storage
from app.jobs.handlers.parse_book import cover_key
from app.models import Book, BookFormat, BookStatus, Chapter, JobStatus, Segment
from tests.fixtures.build_pdfs import LOREM_VI, build_pdf, cp1258_bytes, jpeg, prose_lines

from .helpers import SM, collect_events, create_uploaded_book, fast_settings, run_parse

pytestmark = pytest.mark.integration

TXT = f"Số đỏ\n\nTác giả: Vũ Trọng Phụng\n\nChương 1\n\n{LOREM_VI}\n\nChương 2\n\n{LOREM_VI}\n"


def pdf_book() -> bytes:
    pages = [
        [],
        ["CHƯƠNG 1", *prose_lines(5), "1"],
        ["CHƯƠNG 2", *prose_lines(5), "2"],
        ["Bản quyền", "ISBN 978-0-306-40615-7", "3"],
    ]
    return build_pdf(
        pages, info={"/Title": "Đồi gió hú", "/Author": "Emily Brontë"}, cover_jpeg=jpeg()
    )


async def _book(sm: SM, book_id: uuid.UUID) -> Book:
    async with sm() as s:
        book = await s.get(Book, book_id)
        assert book is not None
        return book


async def _chapters(sm: SM, book_id: uuid.UUID) -> list[tuple[str, int]]:
    async with sm() as s:
        rows = (
            await s.execute(
                select(Chapter.title, Chapter.id)
                .where(Chapter.book_id == book_id)
                .order_by(Chapter.idx)
            )
        ).all()
        out = []
        for title, chapter_id in rows:
            count = len(
                (await s.scalars(select(Segment).where(Segment.chapter_id == chapter_id))).all()
            )
            out.append((title, count))
        return out


@pytest.mark.parametrize("encode", [str.encode, cp1258_bytes], ids=["utf-8", "cp1258"])
async def test_txt_book_is_parsed_into_review(
    db_sessionmaker: SM, minio_storage: Storage, encode: Callable[[str], bytes]
) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(
        sm, minio_storage, encode(TXT), format=BookFormat.TXT, title="so-do"
    )
    assert await run_parse(sm, minio_storage, book_id) is JobStatus.DONE
    book = await _book(sm, book_id)
    assert book.status is BookStatus.REVIEW
    assert (book.title, book.authors, book.language) == ("Số đỏ", ["Vũ Trọng Phụng"], "vi")
    assert book.metadata_extracted is not None and book.metadata_extracted["title"] == "Số đỏ"
    chapters = await _chapters(sm, book_id)
    assert [t for t, _ in chapters] == ["Chương 1", "Chương 2"]
    assert all(n >= 2 for _, n in chapters)  # heading + sentences


async def test_pdf_book_is_parsed_with_cover_and_isbn(
    db_sessionmaker: SM, minio_storage: Storage
) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, pdf_book(), format=BookFormat.PDF)
    assert await run_parse(sm, minio_storage, book_id) is JobStatus.DONE
    book = await _book(sm, book_id)
    assert (book.title, book.authors, book.isbn) == (
        "Đồi gió hú",
        ["Emily Brontë"],
        "9780306406157",
    )
    assert book.cover_key == cover_key(book_id)
    assert minio_storage.exists(cover_key(book_id))
    assert [t for t, _ in await _chapters(sm, book_id)] == ["CHƯƠNG 1", "CHƯƠNG 2"]

    # Lexicon/metadata edits re-parse the stored PDF: same chapters, nothing changes.
    async with session_scope(sm) as s:
        result = await resegment_book(s, minio_storage, fast_settings(), book_id)
    assert result.chapters_changed == 0


@pytest.mark.parametrize(
    ("data", "fmt", "code"),
    [
        (build_pdf([[], []], cover_jpeg=jpeg()), BookFormat.PDF, "pdf_no_text_layer"),
        (
            build_pdf([prose_lines(3)] * 2, user_password="pw", owner_password="o"),
            BookFormat.PDF,
            "pdf_encrypted",
        ),
        (b"%PDF-1.7\nnot really a pdf", BookFormat.PDF, "pdf_invalid"),
        (TXT.encode(), BookFormat.PDF, "format_mismatch"),
        (b"\n\n   \n", BookFormat.TXT, "no_text"),
    ],
    ids=["scanned", "encrypted", "damaged", "txt-as-pdf", "empty-txt"],
)
async def test_unreadable_files_fail_the_book_with_a_code(
    db_sessionmaker: SM,
    minio_storage: Storage,
    migrated_db_url: str,
    data: bytes,
    fmt: BookFormat,
    code: str,
) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, data, format=fmt)
    async with collect_events(migrated_db_url) as received:
        assert await run_parse(sm, minio_storage, book_id) is JobStatus.FAILED
    assert (await _book(sm, book_id)).status is BookStatus.FAILED
    failed = [e.data for e in received if e.type is EventType.BOOK_FAILED]
    assert len(failed) == 1
    assert failed[0]["code"] == code
    assert failed[0]["reason"]
