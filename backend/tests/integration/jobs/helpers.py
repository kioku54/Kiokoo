"""Factories and polling helpers for the job queue tests."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.jobs import queue
from app.models import (
    Book,
    BookFormat,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    Render,
    Voice,
    VoiceKind,
)


@dataclass(frozen=True)
class RenderRefs:
    book_id: uuid.UUID
    render_id: uuid.UUID
    chapter_ids: list[uuid.UUID]


async def make_render(
    sm: async_sessionmaker[AsyncSession],
    *,
    chapters: int = 1,
    chapter_status: ChapterAudioStatus = ChapterAudioStatus.PENDING,
) -> RenderRefs:
    async with session_scope(sm) as s:
        book = Book(
            status=BookStatus.READY,
            source_key="books/x/source.epub",
            source_sha=uuid.uuid4().hex,
            format=BookFormat.EPUB,
            title="t",
        )
        voice = Voice(name="v", kind=VoiceKind.PRESET, engine="fake")
        s.add_all([book, voice])
        await s.flush()
        render = Render(book_id=book.id, voice_id=voice.id, engine="fake", engine_version="1")
        chapter_rows = [Chapter(book_id=book.id, idx=i, title=f"c{i}") for i in range(chapters)]
        s.add(render)
        s.add_all(chapter_rows)
        await s.flush()
        s.add_all(
            ChapterAudio(render_id=render.id, chapter_id=c.id, status=chapter_status)
            for c in chapter_rows
        )
        return RenderRefs(book.id, render.id, [c.id for c in chapter_rows])


async def add_job(
    sm: async_sessionmaker[AsyncSession],
    kind: JobKind = JobKind.SEND_PUSH,
    *,
    priority: int = 100,
    payload: dict[str, Any] | None = None,
    **kwargs: Any,
) -> int:
    """Enqueue one job in its own transaction (so each gets its own created_at)."""
    async with session_scope(sm) as s:
        job = await queue.enqueue(s, kind, payload or {}, priority=priority, **kwargs)
        return job.id


async def get_job(sm: async_sessionmaker[AsyncSession], job_id: int) -> Job:
    async with sm() as s:
        job = await s.get(Job, job_id)
        assert job is not None
        return job


async def chapter_status(
    sm: async_sessionmaker[AsyncSession], render_id: uuid.UUID, chapter_id: uuid.UUID
) -> ChapterAudioStatus:
    async with sm() as s:
        status = await s.scalar(
            select(ChapterAudio.status).where(
                ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id
            )
        )
        assert status is not None
        return status


async def wait_until(
    predicate: Callable[[], Awaitable[bool]], *, within_s: float = 5.0, every_s: float = 0.02
) -> None:
    async with asyncio.timeout(within_s):
        while not await predicate():  # noqa: ASYNC110  (polls the database)
            await asyncio.sleep(every_s)
