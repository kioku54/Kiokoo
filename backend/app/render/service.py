"""Renders (one book x one voice): creation, status, audio URLs and scheduling actions.

Used by the books, renders and processing routers. All writes happen in the caller's
transaction. Priorities come from :mod:`app.jobs.priority` (architecture Part II §4).
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError, InvalidError, NotFoundError
from app.core.states import CHAPTER_AUDIO
from app.core.storage import Storage
from app.jobs import priority, queue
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
)

_CA = ChapterAudioStatus
# Chapters that need a synth_chapter job to make progress.
NEEDS_SYNTH = (_CA.PENDING, _CA.STALE, _CA.FAILED)

type PriorityFor = Callable[[int], int]  # chapter idx -> job priority


def engine_version(settings: Settings, engine: str) -> str:
    """Engine version pinned into new renders; 422 ``unknown_engine`` if not configured."""
    version = settings.tts_engine_versions.get(engine)
    if version is None:
        raise InvalidError("unknown_engine", f"engine {engine!r} is not available")
    return version


async def get_voice(session: AsyncSession, voice_id: uuid.UUID) -> Voice:
    voice = await session.get(Voice, voice_id)
    if voice is None:
        raise NotFoundError("voice not found", "voice_not_found")
    return voice


async def get_render(session: AsyncSession, render_id: uuid.UUID, *, lock: bool = False) -> Render:
    stmt = select(Render).where(Render.id == render_id)
    if lock:
        stmt = stmt.with_for_update()
    render = await session.scalar(stmt)
    if render is None:
        raise NotFoundError("render not found")
    return render


async def _enqueue_synth(
    session: AsyncSession, render_id: uuid.UUID, chapter_id: uuid.UUID, prio: int
) -> bool:
    job = await queue.enqueue_unique(
        session,
        JobKind.SYNTH_CHAPTER,
        {"render_id": str(render_id), "chapter_id": str(chapter_id)},
        priority=prio,
        render_id=render_id,
        chapter_id=chapter_id,
    )
    return job is not None


async def _clear_default(session: AsyncSession, book_id: uuid.UUID) -> None:
    await session.execute(
        update(Render)
        .where(Render.book_id == book_id, Render.is_default)
        .values(is_default=False)
        .execution_options(synchronize_session="fetch")
    )


async def create_render(
    session: AsyncSession,
    settings: Settings,
    *,
    book_id: uuid.UUID,
    voice: Voice,
    is_default: bool,
    priority_for: PriorityFor,
) -> Render:
    """Create a render with one ``pending`` ``chapter_audio`` per chapter (``total_chars`` =
    characters of ``text_tts``) and a ``synth_chapter`` job per chapter."""
    version = engine_version(settings, voice.engine)
    if is_default:
        await _clear_default(session, book_id)
    render = Render(
        book_id=book_id,
        voice_id=voice.id,
        engine=voice.engine,
        engine_version=version,
        is_default=is_default,
    )
    session.add(render)
    await session.flush()

    chapters = (
        await session.execute(
            select(
                Chapter.id, Chapter.idx, func.coalesce(func.sum(func.length(Segment.text_tts)), 0)
            )
            .outerjoin(Segment, Segment.chapter_id == Chapter.id)
            .where(Chapter.book_id == book_id)
            .group_by(Chapter.id, Chapter.idx)
            .order_by(Chapter.idx)
        )
    ).all()
    if chapters:
        await session.execute(
            insert(ChapterAudio),
            [
                {
                    "render_id": render.id,
                    "chapter_id": chapter_id,
                    "status": _CA.PENDING,
                    "total_chars": int(chars),
                }
                for chapter_id, _, chars in chapters
            ],
        )
    for chapter_id, idx, _ in chapters:
        await _enqueue_synth(session, render.id, chapter_id, priority_for(idx))
    return render


async def requeue_chapters(
    session: AsyncSession, render_id: uuid.UUID, priority_for: PriorityFor
) -> int:
    """``failed`` chapters go back to ``pending``; every ``pending``/``stale`` chapter without
    an active ``synth_chapter`` job gets one. Returns the number of jobs enqueued."""
    assert CHAPTER_AUDIO.can_transition(_CA.FAILED, _CA.PENDING)
    await session.execute(
        update(ChapterAudio)
        .where(ChapterAudio.render_id == render_id, ChapterAudio.status == _CA.FAILED)
        .values(status=_CA.PENDING)
        .execution_options(synchronize_session=False)
    )
    rows = (
        await session.execute(
            select(ChapterAudio.chapter_id, Chapter.idx)
            .join(Chapter, Chapter.id == ChapterAudio.chapter_id)
            .where(
                ChapterAudio.render_id == render_id,
                ChapterAudio.status.in_([_CA.PENDING, _CA.STALE]),
            )
            .order_by(Chapter.idx)
        )
    ).all()
    enqueued = 0
    for chapter_id, idx in rows:
        enqueued += await _enqueue_synth(session, render_id, chapter_id, priority_for(idx))
    return enqueued


async def add_render(
    session: AsyncSession,
    settings: Settings,
    *,
    book_id: uuid.UUID,
    voice_id: uuid.UUID,
    make_default: bool,
) -> Render:
    """Another render of a ``ready`` book with a different voice (background priority).

    One render per voice per book: 409 ``render_exists`` if one is active. A cancelled render
    of that voice is resumed instead (its finished chapters are kept).
    """
    book = await session.scalar(select(Book).where(Book.id == book_id).with_for_update())
    if book is None:
        raise NotFoundError("book not found")
    if book.status != BookStatus.READY:
        raise ConflictError("book_not_ready", "the book must be confirmed first")
    voice = await get_voice(session, voice_id)
    engine_version(settings, voice.engine)
    existing = await session.scalar(
        select(Render).where(Render.book_id == book_id, Render.voice_id == voice_id)
    )
    if existing is None:
        return await create_render(
            session,
            settings,
            book_id=book_id,
            voice=voice,
            is_default=make_default,
            priority_for=priority.background,
        )
    if existing.cancelled_at is None:
        raise ConflictError("render_exists", "this book already has a render with this voice")
    if make_default:
        await _clear_default(session, book_id)
    existing.cancelled_at = None
    existing.paused = False
    existing.is_default = make_default or existing.is_default
    await session.flush()
    await requeue_chapters(session, existing.id, priority.background)
    return existing


async def set_default(session: AsyncSession, render_id: uuid.UUID, is_default: bool) -> Render:
    render = await get_render(session, render_id, lock=True)
    if is_default and not render.is_default:
        if render.cancelled_at is not None:
            raise ConflictError("render_cancelled", "a cancelled render cannot be the default")
        await _clear_default(session, render.book_id)
        render.is_default = True
    elif not is_default:
        render.is_default = False
    await session.flush()
    return render


@dataclass(frozen=True)
class RenderChapter:
    chapter: Chapter
    audio: ChapterAudio


async def render_chapters(session: AsyncSession, render_id: uuid.UUID) -> list[RenderChapter]:
    rows = (
        await session.execute(
            select(Chapter, ChapterAudio)
            .join(ChapterAudio, ChapterAudio.chapter_id == Chapter.id)
            .where(ChapterAudio.render_id == render_id)
            .order_by(Chapter.idx)
        )
    ).all()
    return [RenderChapter(c, a) for c, a in rows]


async def _chapter_audio(
    session: AsyncSession, render_id: uuid.UUID, chapter_id: uuid.UUID
) -> tuple[ChapterAudio, int]:
    row = (
        await session.execute(
            select(ChapterAudio, Chapter.idx)
            .join(Chapter, Chapter.id == ChapterAudio.chapter_id)
            .where(ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("chapter not found in this render")
    return row[0], row[1]


@dataclass(frozen=True)
class AudioUrls:
    audio_url: str
    timings_url: str
    chapter_key: str
    duration_ms: int | None
    expires_at: datetime


async def audio_urls(
    session: AsyncSession,
    storage: Storage,
    settings: Settings,
    render_id: uuid.UUID,
    chapter_id: uuid.UUID,
) -> AudioUrls:
    """Presigned GET URLs (``presign_ttl_s``) of a ``done`` chapter; 409 ``not_ready`` otherwise."""
    audio, _ = await _chapter_audio(session, render_id, chapter_id)
    if (
        audio.status != _CA.DONE
        or audio.audio_key is None
        or audio.timings_key is None
        or audio.chapter_key is None
    ):
        raise ConflictError("not_ready", "the chapter audio is not ready yet")
    ttl = settings.presign_ttl_s
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
    return AudioUrls(
        audio_url=storage.presign_get(audio.audio_key, ttl),  # local computation, no I/O
        timings_url=storage.presign_get(audio.timings_key, ttl),
        chapter_key=audio.chapter_key,
        duration_ms=audio.duration_ms,
        expires_at=expires_at,
    )


@dataclass(frozen=True)
class PrioritizeResult:
    status: ChapterAudioStatus
    jobs_reprioritized: int
    job_enqueued: bool


async def prioritize_chapter(
    session: AsyncSession, render_id: uuid.UUID, chapter_id: uuid.UUID
) -> PrioritizeResult:
    """The user opened a chapter without audio: move its jobs to ``OPEN_CHAPTER``, and queue a
    ``synth_chapter`` if it has none (``failed`` chapters go back to ``pending`` first)."""
    render = await get_render(session, render_id)
    if render.cancelled_at is not None:
        raise ConflictError("render_cancelled", "the render was cancelled")
    audio, _ = await _chapter_audio(session, render_id, chapter_id)
    changed = await queue.reprioritize(
        session, render_id=render_id, chapter_ids=[chapter_id], priority=priority.OPEN_CHAPTER
    )
    enqueued = False
    if audio.status in NEEDS_SYNTH:
        if audio.status == _CA.FAILED:
            await session.execute(
                update(ChapterAudio)
                .where(
                    ChapterAudio.render_id == render_id,
                    ChapterAudio.chapter_id == chapter_id,
                    ChapterAudio.status == _CA.FAILED,
                )
                .values(status=_CA.PENDING)
                .execution_options(synchronize_session=False)
            )
        enqueued = await _enqueue_synth(session, render_id, chapter_id, priority.OPEN_CHAPTER)
    status = await session.scalar(
        select(ChapterAudio.status).where(
            ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id
        )
    )
    assert status is not None
    return PrioritizeResult(status, changed, enqueued)


async def render_ids_of_book(
    session: AsyncSession, book_id: uuid.UUID, *, active_only: bool = False
) -> Sequence[uuid.UUID]:
    stmt = select(Render.id).where(Render.book_id == book_id).order_by(Render.created_at)
    if active_only:
        stmt = stmt.where(Render.cancelled_at.is_(None))
    return (await session.scalars(stmt)).all()
