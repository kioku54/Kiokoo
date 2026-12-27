"""The Processing screen's read model (architecture Part I §9.1, Part II §5).

:func:`processing_list` returns every unfinished book (uploading, parsing, awaiting
confirmation, rendering, failed) in actual queue order with its stage, progress by characters,
ETAs and flags; :func:`processing_detail` adds per-chapter rows for one book. Everything is
derived on read from ``books``, ``chapter_audio``, ``jobs`` and the ETA simulation.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Select, and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.eta.accuracy import EtaRange, eta_range
from app.eta.estimate import Estimate, round_remaining
from app.eta.inputs import DispatcherState, compute_estimate, load_dispatcher_state, utcnow
from app.models import (
    Book,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
    Render,
    SegmentFailure,
)
from app.processing.schemas import (
    EtaRangeOut,
    ProcessingBook,
    ProcessingChapter,
    ProcessingDetail,
    ProcessingList,
)
from app.tts.protocol import SYNTHESIS_FAILED, leading_error_code

# Same text as the parse_book handler shows for transient failures.
GENERIC_FAILED_REASON = "The book could not be processed. Please try again later."
PERMANENT_PREFIX = "PermanentJobError: "

STAGE_UPLOAD = 1
STAGE_METADATA = 2
STAGE_CONFIRM = 3
STAGE_READ_CHAPTERS = 4
STAGE_RENDER = 5
STAGE_ASSEMBLE = 6
STAGE_DONE = 7

_CA = ChapterAudioStatus
_PLAYABLE = (_CA.DONE, _CA.STALE)  # a stale chapter keeps its previous audio
_RENDERING = (_CA.PENDING, _CA.SYNTHESIZING, _CA.STALE, _CA.FAILED)


@dataclass(frozen=True)
class RenderStats:
    """Aggregates over a render's ``chapter_audio`` rows."""

    chapters: int = 0
    done: int = 0
    playable: int = 0
    rendering: int = 0  # pending | synthesizing | stale | failed
    assembling: int = 0
    failed: int = 0
    started: int = 0  # rows past pending, or with some progress
    done_chars: int = 0
    total_chars: int = 0
    chapter0_playable: bool = False

    @property
    def unfinished(self) -> int:
        return self.chapters - self.done


def stage_of(status: BookStatus, stats: RenderStats | None, *, parsed: bool = False) -> int:
    """Stage 1-7 of the Processing card from the book status and its default render."""
    if status is BookStatus.UPLOADING:
        return STAGE_UPLOAD
    if status is BookStatus.UPLOADED:
        return STAGE_METADATA
    if status is BookStatus.REVIEW:
        return STAGE_CONFIRM
    if status is BookStatus.FAILED and stats is None:
        return STAGE_METADATA if parsed else STAGE_UPLOAD
    if stats is None or stats.chapters == 0:
        return STAGE_READ_CHAPTERS
    if stats.done == stats.chapters:
        return STAGE_DONE
    if stats.rendering:
        return STAGE_RENDER if stats.started or stats.playable else STAGE_READ_CHAPTERS
    return STAGE_ASSEMBLE


# ---- Queries ----------------------------------------------------------------------------------


def _unfinished_books() -> Select[Book, Render]:
    pending_render = (
        select(ChapterAudio.render_id)
        .where(ChapterAudio.render_id == Render.id, ChapterAudio.status != _CA.DONE)
        .exists()
    )
    return (
        select(Book, Render)
        .outerjoin(Render, and_(Render.book_id == Book.id, Render.is_default))
        .where(
            or_(
                Book.status.in_(
                    [
                        BookStatus.UPLOADING,
                        BookStatus.UPLOADED,
                        BookStatus.REVIEW,
                        BookStatus.FAILED,
                    ]
                ),
                and_(Book.status == BookStatus.READY, Render.id.is_not(None), pending_render),
            )
        )
    )


async def _render_stats(
    session: AsyncSession, render_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, RenderStats]:
    if not render_ids:
        return {}
    status = ChapterAudio.status
    total = func.coalesce(ChapterAudio.total_chars, Chapter.char_count, 0)
    rows = await session.execute(
        select(
            ChapterAudio.render_id,
            func.count(),
            func.count().filter(status == _CA.DONE),
            func.count().filter(status.in_(_PLAYABLE)),
            func.count().filter(status.in_(_RENDERING)),
            func.count().filter(status == _CA.ASSEMBLING),
            func.count().filter(status == _CA.FAILED),
            func.count().filter(or_(status != _CA.PENDING, ChapterAudio.done_chars > 0)),
            func.coalesce(
                func.sum(case((status == _CA.DONE, total), else_=ChapterAudio.done_chars)), 0
            ),
            func.coalesce(func.sum(total), 0),
            func.bool_or(and_(Chapter.idx == 0, status.in_(_PLAYABLE))),
        )
        .join(Chapter, Chapter.id == ChapterAudio.chapter_id)
        .where(ChapterAudio.render_id.in_(list(render_ids)))
        .group_by(ChapterAudio.render_id)
    )
    out: dict[uuid.UUID, RenderStats] = {}
    for row in rows:
        n = [int(v or 0) for v in row[1:10]]
        out[row[0]] = RenderStats(
            chapters=n[0],
            done=n[1],
            playable=n[2],
            rendering=n[3],
            assembling=n[4],
            failed=n[5],
            started=n[6],
            done_chars=n[7],
            total_chars=n[8],
            chapter0_playable=bool(row[10]),
        )
    return out


async def _renders_with_failed_segments(
    session: AsyncSession, render_ids: Sequence[uuid.UUID], max_attempts: int
) -> set[uuid.UUID]:
    if not render_ids:
        return set()
    rows = await session.scalars(
        select(SegmentFailure.render_id)
        .where(
            SegmentFailure.render_id.in_(list(render_ids)),
            SegmentFailure.attempts >= max_attempts,
        )
        .distinct()
    )
    return set(rows)


async def _render_errors(
    session: AsyncSession, render_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """render_id -> error code of its newest failed ``synth_chapter`` job whose chapter is
    still ``failed`` (e.g. ``quota_exceeded``; ``synthesis_failed`` when the job's error has no
    known code). A chapter retried since then no longer counts."""
    if not render_ids:
        return {}
    rows = await session.execute(
        select(Job.render_id, Job.last_error)
        .join(
            ChapterAudio,
            and_(
                ChapterAudio.render_id == Job.render_id,
                ChapterAudio.chapter_id == Job.chapter_id,
            ),
        )
        .where(
            Job.render_id.in_(list(render_ids)),
            Job.kind == JobKind.SYNTH_CHAPTER,
            Job.status == JobStatus.FAILED,
            ChapterAudio.status == _CA.FAILED,
        )
        .order_by(Job.render_id, Job.id.desc())
        .ext(distinct_on(Job.render_id))
    )
    return {
        render_id: leading_error_code(error) or SYNTHESIS_FAILED
        for render_id, error in rows
        if render_id is not None
    }


async def _parse_failures(
    session: AsyncSession, book_ids: Sequence[uuid.UUID]
) -> dict[str, str | None]:
    """book_id (str) -> last_error of the book's newest ``parse_book`` job (any status)."""
    if not book_ids:
        return {}
    book_key = Job.payload["book_id"].astext
    rows = await session.execute(
        select(book_key, Job.status, Job.last_error)
        .where(Job.kind == JobKind.PARSE_BOOK, book_key.in_([str(b) for b in book_ids]))
        .order_by(book_key, Job.id.desc())
        .ext(distinct_on(book_key))
    )
    return {book: (error if status is JobStatus.FAILED else None) for book, status, error in rows}


def _failed_reason(last_error: str | None) -> str:
    if last_error and last_error.startswith(PERMANENT_PREFIX):
        return last_error.removeprefix(PERMANENT_PREFIX)
    return GENERIC_FAILED_REASON


async def queue_order(session: AsyncSession, render_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    """Renders with queued or running render jobs, in the order the workers will serve them
    (a running job first, then lowest priority, then oldest). Paused/cancelled renders and
    books awaiting confirmation are not in the queue."""
    if not render_ids:
        return []
    rows = await session.execute(
        select(
            Job.render_id,
            func.bool_or(Job.status == JobStatus.RUNNING),
            func.min(Job.priority),
            func.min(Job.created_at),
        )
        .join(Render, Render.id == Job.render_id)
        .join(Book, Book.id == Render.book_id)
        .where(
            Job.render_id.in_(list(render_ids)),
            Job.kind.in_([JobKind.SYNTH_CHAPTER, JobKind.ASSEMBLE_CHAPTER]),
            Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            Render.paused.is_(False),
            Render.cancelled_at.is_(None),
            Book.status != BookStatus.REVIEW,
        )
        .group_by(Job.render_id)
    )
    ordered = sorted(rows, key=lambda r: (not r[1], r[2], r[3], str(r[0])))
    return [render_id for render_id, *_ in ordered if render_id is not None]


# ---- Assembly ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Context:
    now: datetime
    settings: Settings
    dispatcher: DispatcherState
    estimate: Estimate
    accuracy: EtaRange
    stats: dict[uuid.UUID, RenderStats]
    failed_segments: set[uuid.UUID]
    render_errors: dict[uuid.UUID, str]
    parse_errors: dict[str, str | None]
    positions: dict[uuid.UUID, int]
    covered: dict[uuid.UUID, int]  # chapters with an ETA, by render


async def _context(
    session: AsyncSession, settings: Settings, rows: Sequence[tuple[Book, Render | None]]
) -> _Context:
    now = utcnow()
    render_ids = [r.id for _, r in rows if r is not None]
    dispatcher = await load_dispatcher_state(session)
    order = await queue_order(session, render_ids)
    estimate = await compute_estimate(session, settings, now, dispatcher=dispatcher)
    return _Context(
        now=now,
        settings=settings,
        dispatcher=dispatcher,
        estimate=estimate,
        accuracy=await eta_range(session),
        stats=await _render_stats(session, render_ids),
        failed_segments=await _renders_with_failed_segments(
            session, render_ids, settings.tts_segment_max_attempts
        ),
        render_errors=await _render_errors(session, render_ids),
        parse_errors=await _parse_failures(
            session, [b.id for b, _ in rows if b.status is BookStatus.FAILED]
        ),
        positions={render_id: i + 1 for i, render_id in enumerate(order)},
        covered=estimate.chapters_per_render(),
    )


def _book(ctx: _Context, book: Book, render: Render | None) -> ProcessingBook:
    stats = ctx.stats.get(render.id) if render is not None else None
    if render is not None and stats is None:
        stats = RenderStats()
    failed = book.status is BookStatus.FAILED
    parsed = str(book.id) in ctx.parse_errors
    stage = stage_of(book.status, stats if render is not None else None, parsed=parsed)
    paused = bool(render and render.paused)
    cancelled = bool(render and render.cancelled_at is not None)

    eta_first: datetime | None = None
    eta_done: datetime | None = None
    if render is not None and stats is not None and book.status is BookStatus.READY:
        r_eta = ctx.estimate.renders.get(render.id)
        covered = ctx.covered.get(render.id, 0)
        if r_eta is not None:
            if not stats.chapter0_playable:
                eta_first = r_eta.eta_first_listen
            # Only a full ETA if every unfinished chapter is accounted for (no failed/stuck one).
            if covered >= stats.unfinished and stats.failed == 0:
                eta_done = r_eta.eta_done

    remaining_s: int | None = None
    range_out: EtaRangeOut | None = None
    if eta_done is not None:
        remaining = max(0.0, (eta_done - ctx.now).total_seconds())
        remaining_s = round_remaining(remaining)
        low, high = remaining * ctx.accuracy.p10, remaining * ctx.accuracy.p90
        range_out = EtaRangeOut(
            low=ctx.now + timedelta(seconds=low),
            high=ctx.now + timedelta(seconds=high),
            low_remaining_s=round_remaining(low),
            high_remaining_s=round_remaining(high),
        )

    total_chars = stats.total_chars if stats else 0
    progress = 0.0
    if stage == STAGE_DONE:
        progress = 1.0
    elif stats is not None and total_chars > 0:
        progress = min(1.0, stats.done_chars / total_chars)

    return ProcessingBook(
        book_id=book.id,
        title=book.title,
        authors=list(book.authors or []),
        status=book.status,
        render_id=render.id if render is not None else None,
        stage=stage,
        progress=round(progress, 4),
        chapters_ready=stats.playable if stats else 0,
        chapters_total=stats.chapters if stats else 0,
        can_listen_now=bool(stats and stats.chapter0_playable),
        queue_position=ctx.positions.get(render.id) if render is not None else None,
        eta_first_listen=eta_first,
        eta_done=eta_done,
        eta_remaining_s=remaining_s,
        eta_range=range_out,
        eta_rough=ctx.accuracy.rough,
        paused=paused,
        cancelled=cancelled,
        waiting_for_gpu=ctx.dispatcher.waiting_for_gpu
        and stage == STAGE_RENDER
        and not paused
        and not cancelled,
        failed_reason=_failed_reason(ctx.parse_errors.get(str(book.id))) if failed else None,
        failed_chapters=stats.failed if stats else 0,
        render_error=ctx.render_errors.get(render.id) if render is not None else None,
        has_failed_segments=render is not None and render.id in ctx.failed_segments,
        created_at=book.created_at,
    )


def _sort_key(item: ProcessingBook) -> tuple[int, int, datetime]:
    position = item.queue_position
    return (0 if position is not None else 1, position or 0, item.created_at)


def _waiting_since(dispatcher: DispatcherState) -> datetime | None:
    if not dispatcher.waiting_for_gpu or not dispatcher.waiting_since:
        return None
    try:
        return datetime.fromisoformat(dispatcher.waiting_since)
    except ValueError:
        return None


async def processing_list(session: AsyncSession, settings: Settings) -> ProcessingList:
    rows: list[tuple[Book, Render | None]] = [
        (row[0], row[1]) for row in await session.execute(_unfinished_books())
    ]
    ctx = await _context(session, settings, rows)
    books = sorted((_book(ctx, b, r) for b, r in rows), key=_sort_key)
    return ProcessingList(
        books=books,
        waiting_for_gpu=ctx.dispatcher.waiting_for_gpu,
        waiting_since=_waiting_since(ctx.dispatcher),
        generated_at=ctx.now,
    )


async def processing_detail(
    session: AsyncSession, settings: Settings, book_id: uuid.UUID
) -> ProcessingDetail | None:
    row = (
        await session.execute(
            select(Book, Render)
            .outerjoin(Render, and_(Render.book_id == Book.id, Render.is_default))
            .where(Book.id == book_id)
        )
    ).one_or_none()
    if row is None:
        return None
    book, render = row
    ctx = await _context(session, settings, [(book, render)])
    summary = _book(ctx, book, render)

    render_id = render.id if render is not None else None
    query = (
        select(Chapter, ChapterAudio)
        .outerjoin(
            ChapterAudio,
            and_(ChapterAudio.chapter_id == Chapter.id, ChapterAudio.render_id == render_id),
        )
        .where(Chapter.book_id == book_id)
        .order_by(Chapter.idx)
    )
    chapters: list[ProcessingChapter] = []
    for chapter, audio in await session.execute(query):
        total = (
            audio.total_chars
            if audio is not None and audio.total_chars is not None
            else chapter.char_count or 0
        )
        status = audio.status if audio is not None else None
        eta = None
        if render is not None and not (summary.paused or summary.cancelled):
            chapter_eta = ctx.estimate.chapters.get((render.id, chapter.id))
            eta = chapter_eta.ready_at if chapter_eta is not None else None
        chapters.append(
            ProcessingChapter(
                chapter_id=chapter.id,
                idx=chapter.idx,
                title=chapter.title,
                status=status,
                done_chars=total if status is _CA.DONE else (audio.done_chars if audio else 0),
                total_chars=total,
                duration_ms=audio.duration_ms if audio is not None else None,
                eta=eta,
            )
        )
    return ProcessingDetail(**summary.model_dump(), chapters=chapters, generated_at=ctx.now)
