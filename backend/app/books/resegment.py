"""Recompute a book's segments after a metadata or lexicon edit (architecture §3.2, Part II §6).

Used by the API after ``PATCH /books/{id}`` changes ``language``, ``spoken_title`` or
``authors`` (in the request), and by the ``resegment_book`` job after lexicon edits
(:func:`enqueue_resegment`; a global edit can touch every book, far too slow for a request).
Chapters are immutable (they come from the TOC); only their segments are rebuilt, from the
source file, with the current lexicon, intro and settings.

A chapter's segment rows are replaced only if the new list differs. For each changed chapter
and each render of the book, a ``done`` chapter whose ``chapter_key`` changed becomes ``stale``
and gets a ``synth_chapter`` job at priority ``500 + idx``. ``pending``/``stale``/``failed``
chapters need nothing. In-flight chapters (``synthesizing``/``assembling``) need nothing here
either: the dispatcher re-checks the ``chapter_key`` before finishing, and the assembler
re-checks it at commit and marks the chapter stale if the content changed meanwhile.
Cancelled renders are left alone (their jobs are never claimed).

All database writes happen in the caller's transaction (commit them together with the edit).
"""

import asyncio
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.books.lexicon import load_lexicon
from app.books.segments import build_book_segments, intro_text, segment_rows
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.states import transition
from app.core.storage import Storage
from app.ingest import parse_book_file
from app.jobs import priority, queue
from app.models import (
    Book,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
    Render,
    Segment,
)
from app.render.plan import load_chapter_plan
from app.textnorm import Lexicon, SegmentDraft

log = get_logger(__name__)

type SegmentTuple = tuple[int, int, str, str, str, int]


class ResegmentError(Exception):
    """The book cannot be resegmented (missing, or its source no longer matches its chapters)."""


@dataclass(frozen=True)
class ResegmentResult:
    chapters_changed: int
    chapters_stale: int


def _draft_tuple(d: SegmentDraft) -> SegmentTuple:
    return (d.idx, d.para_idx, d.kind, d.text_display, d.text_tts, d.pause_after_ms)


def _row_tuple(s: Segment) -> SegmentTuple:
    return (s.idx, s.para_idx, s.kind.value, s.text_display, s.text_tts, s.pause_after_ms)


def _rebuild(
    data: bytes,
    chapters: Sequence[tuple[int, str]],
    *,
    settings: Settings,
    lexicon: Lexicon,
    intro: str,
    language: str,
) -> list[list[SegmentDraft]]:
    parsed = parse_book_file(data)
    found = [(c.idx, c.title) for c in parsed.chapters]
    if found != list(chapters):
        raise ResegmentError("the source's chapters no longer match the database")
    return build_book_segments(
        parsed.chapters, settings=settings, lexicon=lexicon, intro=intro, language=language
    )


async def resegment_book(
    session: AsyncSession, storage: Storage, settings: Settings, book_id: uuid.UUID
) -> ResegmentResult:
    """Rebuild the segments of ``book_id`` and mark changed ``done`` chapters stale."""
    book = await session.scalar(select(Book).where(Book.id == book_id).with_for_update())
    if book is None:
        raise ResegmentError(f"book {book_id} not found")
    chapters = (
        await session.scalars(
            select(Chapter).where(Chapter.book_id == book_id).order_by(Chapter.idx)
        )
    ).all()
    lexicon = await load_lexicon(session, book_id)
    data = await asyncio.to_thread(storage.get_bytes, book.source_key)
    drafts = await asyncio.to_thread(
        _rebuild,
        data,
        [(c.idx, c.title) for c in chapters],
        settings=settings,
        lexicon=lexicon,
        intro=intro_text(book.title, book.spoken_title, book.authors),
        language=book.language,
    )

    current: dict[uuid.UUID, list[SegmentTuple]] = defaultdict(list)
    for row in await session.scalars(
        select(Segment)
        .where(Segment.chapter_id.in_([c.id for c in chapters]))
        .order_by(Segment.chapter_id, Segment.idx)
    ):
        current[row.chapter_id].append(_row_tuple(row))

    changed: list[Chapter] = []
    for chapter, chapter_drafts in zip(chapters, drafts, strict=True):
        if [_draft_tuple(d) for d in chapter_drafts] == current[chapter.id]:
            continue
        changed.append(chapter)
        await session.execute(delete(Segment).where(Segment.chapter_id == chapter.id))
        if chapter_drafts:
            await session.execute(insert(Segment), segment_rows(chapter.id, chapter_drafts))

    stale = 0
    if changed:
        idx_by_id = {c.id: c.idx for c in changed}
        done = (
            await session.execute(
                select(ChapterAudio.render_id, ChapterAudio.chapter_id, ChapterAudio.chapter_key)
                .join(Render, Render.id == ChapterAudio.render_id)
                .where(
                    Render.book_id == book_id,
                    Render.cancelled_at.is_(None),
                    ChapterAudio.chapter_id.in_(list(idx_by_id)),
                    ChapterAudio.status == ChapterAudioStatus.DONE,
                )
                .order_by(ChapterAudio.render_id, ChapterAudio.chapter_id)
            )
        ).all()
        for render_id, chapter_id, old_key in done:
            plan = await load_chapter_plan(session, render_id, chapter_id)
            if plan.chapter_key == old_key:
                continue
            pk = {"render_id": render_id, "chapter_id": chapter_id}
            await transition(session, ChapterAudio, pk, ChapterAudioStatus.STALE)
            await queue.enqueue_unique(
                session,
                JobKind.SYNTH_CHAPTER,
                {"render_id": str(render_id), "chapter_id": str(chapter_id)},
                priority=priority.stale(idx_by_id[chapter_id]),
                render_id=render_id,
                chapter_id=chapter_id,
            )
            stale += 1

    log.info("resegment.done", book_id=str(book_id), chapters_changed=len(changed), stale=stale)
    return ResegmentResult(chapters_changed=len(changed), chapters_stale=stale)


async def enqueue_resegment(session: AsyncSession, book_id: uuid.UUID) -> bool:
    """Queue a ``resegment_book`` job for ``book_id`` unless one is already queued.

    A queued job reads the lexicon when it runs, so one is enough however many edits come in
    before then. A *running* job does not count: it may have read the lexicon before this
    edit, so a new one is queued behind it (the two serialize on the book row lock).
    Returns True if a job was added. Runs in the caller's transaction.
    """
    key = f"jobs.resegment:{book_id}"
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    existing = await session.scalar(
        select(Job.id)
        .where(
            Job.kind == JobKind.RESEGMENT_BOOK,
            Job.status == JobStatus.QUEUED,
            Job.payload["book_id"].astext == str(book_id),
        )
        .limit(1)
    )
    if existing is not None:
        return False
    await queue.enqueue(
        session,
        JobKind.RESEGMENT_BOOK,
        {"book_id": str(book_id)},
        priority=priority.RESEGMENT_BOOK,
    )
    return True
