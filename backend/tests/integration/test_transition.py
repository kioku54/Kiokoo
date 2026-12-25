"""``app.core.states.transition`` against a real database."""

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.core.states import IllegalTransition, TransitionTargetNotFound, transition
from app.models import (
    Book,
    BookFormat,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
    Render,
    Voice,
    VoiceKind,
)

pytestmark = pytest.mark.integration


async def _book(s: AsyncSession, status: BookStatus = BookStatus.UPLOADING) -> Book:
    book = Book(
        status=status,
        source_key="books/x/source.epub",
        source_sha=uuid.uuid4().hex,
        format=BookFormat.EPUB,
        title="t",
    )
    s.add(book)
    await s.flush()
    return book


async def test_book_happy_path_with_extra_values(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_scope(db_sessionmaker) as s:
        book = await _book(s)
        book_id = book.id

    async with session_scope(db_sessionmaker) as s:
        loaded = await s.get(Book, book_id)
        assert loaded is not None and loaded.status is BookStatus.UPLOADING
        row = await transition(
            s, Book, book_id, BookStatus.UPLOADED, extra_values={"size_bytes": 123}
        )
        # The returned row is the identity-map object, refreshed from RETURNING.
        assert row is loaded
        assert (row.status, row.size_bytes) == (BookStatus.UPLOADED, 123)

    async with session_scope(db_sessionmaker) as s:
        row = await transition(s, Book, book_id, BookStatus.REVIEW)
        assert row.status is BookStatus.REVIEW
        stored = (await s.execute(select(Book.status).where(Book.id == book_id))).scalar_one()
        assert stored is BookStatus.REVIEW


async def test_illegal_transition_reports_current_status(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_scope(db_sessionmaker) as s:
        book_id = (await _book(s)).id

    async with session_scope(db_sessionmaker) as s:
        with pytest.raises(IllegalTransition) as exc:
            await transition(s, Book, book_id, BookStatus.READY)
        assert not isinstance(exc.value, TransitionTargetNotFound)
        assert exc.value.current is BookStatus.UPLOADING
        assert exc.value.to is BookStatus.READY

        # No status may move back to `uploading`: rejected without touching the row.
        with pytest.raises(IllegalTransition):
            await transition(s, Book, book_id, BookStatus.UPLOADING)

        status = (await s.execute(select(Book.status).where(Book.id == book_id))).scalar_one()
        assert status is BookStatus.UPLOADING


async def test_not_found(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(db_sessionmaker) as s:
        with pytest.raises(TransitionTargetNotFound):
            await transition(s, Book, uuid.uuid4(), BookStatus.UPLOADED)
        with pytest.raises(TransitionTargetNotFound):
            await transition(s, Job, 999_999, JobStatus.RUNNING)


async def test_composite_pk_and_job(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(db_sessionmaker) as s:
        book = await _book(s, BookStatus.READY)
        voice = Voice(name="v", kind=VoiceKind.PRESET, engine="e")
        s.add(voice)
        await s.flush()
        chapter = Chapter(book_id=book.id, idx=0, title="c")
        render = Render(book_id=book.id, voice_id=voice.id, engine="e", engine_version="1")
        s.add_all([chapter, render])
        await s.flush()
        s.add(
            ChapterAudio(
                render_id=render.id, chapter_id=chapter.id, status=ChapterAudioStatus.PENDING
            )
        )
        job = Job(kind=JobKind.SYNTH_CHAPTER, payload={}, render_id=render.id)
        s.add(job)
        await s.flush()
        pk = {"render_id": render.id, "chapter_id": chapter.id}
        job_id = job.id

    async with session_scope(db_sessionmaker) as s:
        ca = await transition(s, ChapterAudio, pk, ChapterAudioStatus.SYNTHESIZING)
        assert ca.status is ChapterAudioStatus.SYNTHESIZING
        ca = await transition(s, ChapterAudio, pk, ChapterAudioStatus.PENDING)  # yield
        assert ca.status is ChapterAudioStatus.PENDING

        j = await transition(
            s,
            Job,
            job_id,
            JobStatus.RUNNING,
            extra_values={"locked_at": func.now(), "heartbeat_at": func.now()},
        )
        assert j.status is JobStatus.RUNNING and j.locked_at is not None
        j = await transition(s, Job, job_id, JobStatus.CANCELLED)
        assert j.status is JobStatus.CANCELLED

        with pytest.raises(IllegalTransition) as exc:
            await transition(s, Job, job_id, JobStatus.RUNNING)
        assert exc.value.current is JobStatus.CANCELLED


async def test_bad_arguments(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(db_sessionmaker) as s:
        with pytest.raises(TypeError):
            await transition(s, Book, uuid.uuid4(), JobStatus.FAILED)
        with pytest.raises(ValueError, match="composite"):
            await transition(s, ChapterAudio, uuid.uuid4(), ChapterAudioStatus.PENDING)
        with pytest.raises(ValueError, match="extra_values"):
            await transition(
                s, Book, uuid.uuid4(), BookStatus.UPLOADED, extra_values={"status": "x"}
            )
