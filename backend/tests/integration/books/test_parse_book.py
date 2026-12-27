"""``parse_book`` end to end on an embedded worker, against Postgres and MinIO."""

import uuid

import pytest
from sqlalchemy import select

from app.books.segments import build_book_segments, intro_text
from app.core.events import EventType
from app.core.storage import Storage
from app.ingest import parse_epub
from app.jobs.handlers.parse_book import cover_key
from app.models import Book, BookStatus, Chapter, Job, JobStatus, Lexicon, Segment
from app.textnorm import Lexicon as TextLexicon
from tests.fixtures.build_epubs import epub2_metadata_rich, epub2_ncx, not_a_zip

from .helpers import SM, collect_events, create_uploaded_book, fast_settings, run_parse

pytestmark = pytest.mark.integration


async def _chapters_and_segments(sm: SM, book_id: uuid.UUID) -> list[tuple[Chapter, list[tuple]]]:
    async with sm() as s:
        chapters = (
            await s.scalars(select(Chapter).where(Chapter.book_id == book_id).order_by(Chapter.idx))
        ).all()
        out = []
        for c in chapters:
            segs = (
                await s.scalars(
                    select(Segment).where(Segment.chapter_id == c.id).order_by(Segment.idx)
                )
            ).all()
            out.append(
                (
                    c,
                    [
                        (g.idx, g.para_idx, g.kind.value, g.text_display, g.text_tts)
                        + (g.text_hash, g.pause_after_ms)
                        for g in segs
                    ],
                )
            )
        return out


async def _book(sm: SM, book_id: uuid.UUID) -> Book:
    async with sm() as s:
        book = await s.get(Book, book_id)
        assert book is not None
        return book


async def test_parses_book_into_review(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
) -> None:
    sm = db_sessionmaker
    data = epub2_metadata_rich()
    async with sm.begin() as s:
        s.add(Lexicon(book_id=None, term="Nội dung", spoken="nội dung chính"))
    book_id = await create_uploaded_book(sm, minio_storage, data)

    async with collect_events(migrated_db_url) as received:
        assert await run_parse(sm, minio_storage, book_id) is JobStatus.DONE

    book = await _book(sm, book_id)
    parsed = parse_epub(data)
    meta = parsed.metadata
    assert book.status is BookStatus.REVIEW
    assert (book.title, tuple(book.authors), book.language) == (meta.title, meta.authors, "vi")
    assert book.description == meta.description and book.publisher == meta.publisher
    assert (book.published_year, book.isbn) == (meta.published_year, meta.isbn)
    assert (book.series, book.series_index, tuple(book.tags)) == (
        meta.series,
        meta.series_index,
        meta.tags,
    )
    assert book.metadata_extracted == meta.to_extracted_json()
    assert meta.cover is not None
    assert book.cover_key == cover_key(book_id)
    assert minio_storage.get_bytes(cover_key(book_id)) == meta.cover.data

    expected = build_book_segments(
        parsed.chapters,
        settings=fast_settings(),
        lexicon=TextLexicon([("Nội dung", "nội dung chính")]),
        intro=intro_text(meta.title, None, meta.authors),
        language="vi",
    )
    stored = await _chapters_and_segments(sm, book_id)
    assert [(c.idx, c.title, c.group_title, c.source_href, c.char_count) for c, _ in stored] == [
        (c.idx, c.title, c.group_title, c.source_href, c.char_count) for c in parsed.chapters
    ]
    assert [segs for _, segs in stored] == [
        [
            (d.idx, d.para_idx, d.kind, d.text_display, d.text_tts, d.text_hash, d.pause_after_ms)
            for d in drafts
        ]
        for drafts in expected
    ]
    first = stored[0][1]
    assert first[0][2] == "intro" and first[0][3] == "Mùa hoa gạo, Nguyễn Văn An, Trần Thị Bình"
    assert any("nội dung chính" in s[4] for s in first)  # lexicon applied

    ready = [e for e in received if e.type is EventType.BOOK_READY_FOR_REVIEW]
    assert [e.data for e in ready] == [{"book_id": str(book_id), "chapters": 1}]


async def test_rerun_is_idempotent(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, epub2_ncx())
    assert await run_parse(sm, minio_storage, book_id) is JobStatus.DONE
    before = await _chapters_and_segments(sm, book_id)

    # A second job for a book already in review finishes without touching it.
    assert await run_parse(sm, minio_storage, book_id) is JobStatus.DONE
    after = await _chapters_and_segments(sm, book_id)
    assert [(c.id, segs) for c, segs in after] == [(c.id, segs) for c, segs in before]

    # Re-running while still `uploaded` (crash after commit is impossible, but a manual reset
    # is not) replaces the chapters instead of duplicating them.
    async with sm.begin() as s:
        book = await s.get(Book, book_id)
        assert book is not None
        book.status = BookStatus.UPLOADED
    assert await run_parse(sm, minio_storage, book_id) is JobStatus.DONE
    again = await _chapters_and_segments(sm, book_id)
    assert [(c.idx, segs) for c, segs in again] == [(c.idx, segs) for c, segs in before]
    assert len(again) == 3


async def _assert_failed(
    sm: SM, book_id: uuid.UUID, received: list, reason: str | None = None
) -> None:
    book = await _book(sm, book_id)
    assert book.status is BookStatus.FAILED
    async with sm() as s:
        assert (await s.scalars(select(Chapter).where(Chapter.book_id == book_id))).all() == []
    failed = [e.data for e in received if e.type is EventType.BOOK_FAILED]
    assert len(failed) == 1 and failed[0]["book_id"] == str(book_id)
    if reason is not None:
        assert failed[0]["reason"] == reason


async def test_checksum_mismatch_fails_the_book(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, epub2_ncx())
    async with sm.begin() as s:
        book = await s.get(Book, book_id)
        assert book is not None
        book.source_sha = "0" * 64

    async with collect_events(migrated_db_url) as received:
        assert await run_parse(sm, minio_storage, book_id) is JobStatus.FAILED
    await _assert_failed(sm, book_id, received, "The uploaded file does not match its checksum.")


async def test_non_epub_fails_the_book(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, not_a_zip())
    async with collect_events(migrated_db_url) as received:
        assert await run_parse(sm, minio_storage, book_id) is JobStatus.FAILED
    await _assert_failed(
        sm,
        book_id,
        received,
        "The file's content does not match its extension: expected an EPUB, found a text file.",
    )
    failed = [e.data for e in received if e.type is EventType.BOOK_FAILED]
    assert failed[0]["code"] == "format_mismatch"


async def test_transient_errors_fail_the_book_after_the_last_attempt(
    db_sessionmaker: SM,
    minio_storage: Storage,
    migrated_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, epub2_ncx())
    calls = 0

    def unavailable(key: str) -> bytes:
        nonlocal calls
        calls += 1
        raise ConnectionError("minio unavailable")

    monkeypatch.setattr(minio_storage, "get_bytes", unavailable)
    async with collect_events(migrated_db_url) as received:
        assert await run_parse(sm, minio_storage, book_id) is JobStatus.FAILED
    assert calls == 3
    await _assert_failed(sm, book_id, received)
    async with sm() as s:
        job = (await s.scalars(select(Job))).one()
    assert job.attempts == 3


async def test_permanent_failure_records_job_error(
    db_sessionmaker: SM, minio_storage: Storage
) -> None:
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, not_a_zip())
    assert await run_parse(sm, minio_storage, book_id) is JobStatus.FAILED
    async with sm() as s:
        job = (await s.scalars(select(Job))).one()
    assert job.attempts == 1 and job.last_error and "does not match its extension" in job.last_error


async def test_missing_dc_title_keeps_the_title_from_init(
    db_sessionmaker: SM, minio_storage: Storage
) -> None:
    from tests.fixtures.build_epubs import epub2_guide_cover_no_title

    sm = db_sessionmaker
    book_id = await create_uploaded_book(
        sm, minio_storage, epub2_guide_cover_no_title(), title="Tên lấy từ tên file"
    )
    assert await run_parse(sm, minio_storage, book_id) is JobStatus.DONE
    assert (await _book(sm, book_id)).title == "Tên lấy từ tên file"
