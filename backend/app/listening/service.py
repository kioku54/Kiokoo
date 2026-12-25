"""Listening position, bookmarks and read-along text (architecture §9.2, §9.3, Part II §4, §6).

* Position sync is last-write-wins on ``updated_at`` (clamped to the server clock, so a device
  whose clock runs ahead cannot win every future sync). Every sync also recomputes the
  lookahead: the next :data:`priority.LOOKAHEAD_CHAPTERS` chapters of the render that still
  need audio are promoted to :data:`priority.LOOKAHEAD`.
* Bookmarks are only created or deleted by id, so they never conflict between devices; the
  client may generate the id itself so an offline create can be re-sent safely.

All writes happen in the caller's transaction.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs import priority, queue
from app.models import (
    Book,
    Bookmark,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    JobKind,
    PlaybackProgress,
    Render,
    Segment,
)


class InvalidReference(Exception):
    """A referenced row (render, chapter) does not exist or belongs to another book."""


# ---- Progress ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProgressResult:
    applied: bool  # False: the stored row was newer (or equal) and was kept
    progress: PlaybackProgress  # the current server row, whichever won


async def book_exists(session: AsyncSession, book_id: uuid.UUID) -> bool:
    return await session.scalar(select(Book.id).where(Book.id == book_id)) is not None


async def get_progress(session: AsyncSession, book_id: uuid.UUID) -> PlaybackProgress | None:
    return await session.get(PlaybackProgress, book_id)


async def put_progress(
    session: AsyncSession,
    book_id: uuid.UUID,
    *,
    render_id: uuid.UUID,
    chapter_id: uuid.UUID,
    position_ms: int,
    speed: float,
    finished: bool,
    updated_at: datetime,
    now: datetime | None = None,
) -> ProgressResult:
    """Store the position if ``updated_at`` is newer than the stored one, then schedule the
    lookahead for the winning position. The caller checks that the book exists."""
    render_book = await session.scalar(select(Render.book_id).where(Render.id == render_id))
    if render_book != book_id:
        raise InvalidReference("render does not belong to this book")
    chapter_book = await session.scalar(select(Chapter.book_id).where(Chapter.id == chapter_id))
    if chapter_book != book_id:
        raise InvalidReference("chapter does not belong to this book")

    now = now or datetime.now(UTC)
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    updated_at = min(updated_at, now)

    stmt = pg_insert(PlaybackProgress).values(
        book_id=book_id,
        render_id=render_id,
        chapter_id=chapter_id,
        position_ms=position_ms,
        speed=speed,
        finished=finished,
        updated_at=updated_at,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[PlaybackProgress.book_id],
        set_={
            "render_id": stmt.excluded.render_id,
            "chapter_id": stmt.excluded.chapter_id,
            "position_ms": stmt.excluded.position_ms,
            "speed": stmt.excluded.speed,
            "finished": stmt.excluded.finished,
            "updated_at": stmt.excluded.updated_at,
        },
        where=PlaybackProgress.updated_at < stmt.excluded.updated_at,
    ).returning(PlaybackProgress.book_id)
    applied = (await session.execute(stmt)).first() is not None

    current = (
        await session.execute(
            select(PlaybackProgress)
            .where(PlaybackProgress.book_id == book_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    await schedule_lookahead(session, current.render_id, current.chapter_id)
    return ProgressResult(applied=applied, progress=current)


_LOOKAHEAD_SKIP = (ChapterAudioStatus.DONE, ChapterAudioStatus.FAILED)
_NEEDS_JOB = (ChapterAudioStatus.PENDING, ChapterAudioStatus.STALE)


async def schedule_lookahead(
    session: AsyncSession, render_id: uuid.UUID, chapter_id: uuid.UUID
) -> list[uuid.UUID]:
    """Promote the next chapters after ``chapter_id`` that still need audio (Part II §4).

    Takes the first :data:`priority.LOOKAHEAD_CHAPTERS` chapters after the current one whose
    ``chapter_audio`` is neither ``done`` nor ``failed`` (a failed chapter waits for an explicit
    retry). Their active jobs are promoted to :data:`priority.LOOKAHEAD` (never demoted), and a
    ``pending``/``stale`` chapter without an active ``synth_chapter`` job gets one. Cancelled
    renders are skipped. Returns the chapter ids considered.
    """
    cancelled_at = await session.scalar(select(Render.cancelled_at).where(Render.id == render_id))
    if cancelled_at is not None:
        return []
    current_idx = select(Chapter.idx).where(Chapter.id == chapter_id).scalar_subquery()
    rows = (
        await session.execute(
            select(ChapterAudio.chapter_id, ChapterAudio.status)
            .join(Chapter, Chapter.id == ChapterAudio.chapter_id)
            .where(
                ChapterAudio.render_id == render_id,
                Chapter.idx > current_idx,
                ChapterAudio.status.not_in(_LOOKAHEAD_SKIP),
            )
            .order_by(Chapter.idx)
            .limit(priority.LOOKAHEAD_CHAPTERS)
        )
    ).all()
    chapter_ids = [cid for cid, _ in rows]
    if not chapter_ids:
        return []
    await queue.reprioritize(
        session, render_id=render_id, priority=priority.LOOKAHEAD, chapter_ids=chapter_ids
    )
    for cid, status in rows:
        if status in _NEEDS_JOB:
            await queue.enqueue_unique(
                session,
                JobKind.SYNTH_CHAPTER,
                {"render_id": str(render_id), "chapter_id": str(cid)},
                priority=priority.LOOKAHEAD,
                render_id=render_id,
                chapter_id=cid,
            )
    return chapter_ids


# ---- Bookmarks --------------------------------------------------------------------------------


@dataclass(frozen=True)
class BookmarkRow:
    bookmark: Bookmark
    book_id: uuid.UUID


async def list_bookmarks(session: AsyncSession, book_id: uuid.UUID | None) -> list[BookmarkRow]:
    """Bookmarks of one book (or of every book), in reading order."""
    stmt = select(Bookmark, Chapter.book_id).join(Chapter, Chapter.id == Bookmark.chapter_id)
    if book_id is not None:
        stmt = stmt.where(Chapter.book_id == book_id)
    stmt = stmt.order_by(
        Chapter.book_id, Chapter.idx, Bookmark.position_ms, Bookmark.created_at, Bookmark.id
    )
    return [BookmarkRow(b, bid) for b, bid in (await session.execute(stmt)).all()]


async def create_bookmark(
    session: AsyncSession,
    *,
    bookmark_id: uuid.UUID | None,
    chapter_id: uuid.UUID,
    position_ms: int,
    note: str | None,
) -> BookmarkRow:
    """Create a bookmark. Re-sending an existing id returns the stored bookmark unchanged."""
    book_id = await session.scalar(select(Chapter.book_id).where(Chapter.id == chapter_id))
    if book_id is None:
        raise InvalidReference("chapter not found")
    bookmark_id = bookmark_id or uuid.uuid4()
    await session.execute(
        pg_insert(Bookmark)
        .values(id=bookmark_id, chapter_id=chapter_id, position_ms=position_ms, note=note)
        .on_conflict_do_nothing(index_elements=[Bookmark.id])
    )
    row = (
        await session.execute(
            select(Bookmark, Chapter.book_id)
            .join(Chapter, Chapter.id == Bookmark.chapter_id)
            .where(Bookmark.id == bookmark_id)
        )
    ).one()
    return BookmarkRow(row[0], row[1])


async def delete_bookmark(session: AsyncSession, bookmark_id: uuid.UUID) -> bool:
    result = await session.execute(
        delete(Bookmark).where(Bookmark.id == bookmark_id).returning(Bookmark.id)
    )
    return result.first() is not None


# ---- Read-along text --------------------------------------------------------------------------


@dataclass(frozen=True)
class ChapterText:
    chapter: Chapter
    segments: list[Segment]


async def chapter_text(session: AsyncSession, chapter_id: uuid.UUID) -> ChapterText | None:
    """The chapter's display segments in order. Continuation pieces of a long sentence (empty
    ``text_display``, their text is in the first piece) are skipped."""
    chapter = await session.get(Chapter, chapter_id)
    if chapter is None:
        return None
    segments = (
        await session.scalars(
            select(Segment)
            .where(Segment.chapter_id == chapter_id, Segment.text_display != "")
            .order_by(Segment.idx)
        )
    ).all()
    return ChapterText(chapter, list(segments))
