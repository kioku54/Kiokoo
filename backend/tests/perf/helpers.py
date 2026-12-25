"""Book setup shared by the performance tests."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.core.storage import Storage
from app.jobs import priority, queue
from app.jobs.handlers.parse_book import parse_book
from app.jobs.registry import JobContext
from app.models import (
    Book,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    JobKind,
    Render,
    Segment,
    Voice,
    VoiceKind,
)
from tests.integration.books.helpers import create_uploaded_book, enqueue_parse

SM = async_sessionmaker[AsyncSession]


async def parse_now(sm: SM, storage: Storage, settings: Settings, data: bytes) -> uuid.UUID:
    """Upload ``data`` and run the real ``parse_book`` handler on it (book ends in review)."""
    book_id = await create_uploaded_book(sm, storage, data)
    await enqueue_parse(sm, book_id)
    job = await queue.claim(sm, (JobKind.PARSE_BOOK,), "perf")
    assert job is not None
    await parse_book(JobContext(job=job, sessionmaker=sm, storage=storage, settings=settings))
    return book_id


async def start_render(
    sm: SM,
    book_id: uuid.UUID,
    *,
    seed: int,
    chapters: Sequence[int] | None = None,
    default: bool = True,
) -> tuple[uuid.UUID, dict[int, uuid.UUID]]:
    """What ``POST /books/{id}/confirm`` does: a render with a new voice (so nothing is
    cached), ``chapter_audio`` rows and ``synth_chapter`` jobs (only for ``chapters`` if
    given). Returns the render id and chapter ids by idx."""
    async with session_scope(sm) as s:
        voice = Voice(name=f"v{seed}", kind=VoiceKind.PRESET, engine="fake", params={"seed": seed})
        s.add(voice)
        await s.flush()
        render = Render(
            book_id=book_id,
            voice_id=voice.id,
            engine="fake",
            engine_version="1",
            is_default=default,
        )
        s.add(render)
        book = await s.get(Book, book_id)
        assert book is not None
        book.status = BookStatus.READY
        await s.flush()
        rows = (
            await s.execute(
                select(Chapter.id, Chapter.idx, func.sum(func.length(Segment.text_tts)))
                .join(Segment, Segment.chapter_id == Chapter.id)
                .where(Chapter.book_id == book_id)
                .group_by(Chapter.id, Chapter.idx)
                .order_by(Chapter.idx)
            )
        ).all()
        ids: dict[int, uuid.UUID] = {}
        for chapter_id, idx, chars in rows:
            ids[idx] = chapter_id
            s.add(
                ChapterAudio(
                    render_id=render.id,
                    chapter_id=chapter_id,
                    status=ChapterAudioStatus.PENDING,
                    total_chars=int(chars),
                )
            )
            if chapters is None or idx in chapters:
                await queue.enqueue_unique(
                    s,
                    JobKind.SYNTH_CHAPTER,
                    {"render_id": str(render.id), "chapter_id": str(chapter_id)},
                    priority=priority.new_render_chapter(idx),
                    render_id=render.id,
                    chapter_id=chapter_id,
                )
        return render.id, ids
