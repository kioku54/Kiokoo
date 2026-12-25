"""Load the ETA inputs from Postgres and run :func:`app.eta.estimate.estimate`.

Read-only: rows of ``jobs``, ``chapter_audio``, ``renders``, ``engine_stats`` and the
``settings`` rows written by the dispatcher and the assembler.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.eta.estimate import (
    DEFAULT_ASSEMBLE_S_PER_AUDIO_S,
    AssemblingChapter,
    Estimate,
    EstimateParams,
    SynthJob,
    estimate,
)
from app.models import (
    Book,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    EngineStats,
    Job,
    JobKind,
    JobStatus,
    Render,
    Setting,
    Voice,
)
from app.render.plan import render_voice_key
from app.render.speed import get_assemble_speed

# ``settings`` keys written by app.dispatch.dispatcher (STATUS_KEY, OVERHEAD_KEY). Not imported
# from there: the dispatcher imports app.eta.accuracy (claim hook). A unit test checks they match.
DISPATCHER_STATUS_KEY = "dispatcher.status"
DISPATCHER_OVERHEAD_KEY = "dispatcher.overhead_s"


@dataclass(frozen=True)
class DispatcherState:
    waiting_for_gpu: bool = False
    waiting_since: str | None = None
    overhead_ewma_s: float = 0.0
    last_request_at: datetime | None = None  # last successful endpoint request


def utcnow() -> datetime:
    return datetime.now(UTC)


async def _setting(session: AsyncSession, key: str) -> Any:
    return await session.scalar(select(Setting.value).where(Setting.key == key))


async def load_dispatcher_state(session: AsyncSession) -> DispatcherState:
    status = await _setting(session, DISPATCHER_STATUS_KEY) or {}
    overhead = await _setting(session, DISPATCHER_OVERHEAD_KEY) or {}
    at: datetime | None = None
    if overhead.get("at"):
        try:
            at = datetime.fromisoformat(str(overhead["at"]))
        except ValueError:
            at = None
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
    return DispatcherState(
        waiting_for_gpu=status.get("state") == "waiting_for_gpu",
        waiting_since=status.get("since"),
        overhead_ewma_s=float(overhead.get("ewma_s") or 0.0),
        last_request_at=at,
    )


async def load_params(
    session: AsyncSession,
    settings: Settings,
    now: datetime,
    *,
    dispatcher: DispatcherState | None = None,
    endpoint_busy: bool = False,
) -> EstimateParams:
    """Measured speeds and overheads. ``endpoint_busy``: a synth job is running right now."""
    dispatcher = dispatcher or await load_dispatcher_state(session)
    rates = {
        (engine, voice_key): float(rate)
        for engine, voice_key, rate in await session.execute(
            select(EngineStats.engine, EngineStats.voice_key, EngineStats.chars_per_sec)
        )
    }
    speed = await get_assemble_speed(session)
    last = dispatcher.last_request_at
    idle = not endpoint_busy and (
        last is None or (now - last).total_seconds() > settings.eta_endpoint_idle_after_s
    )
    return EstimateParams(
        rates=rates,
        default_chars_per_sec=settings.eta_default_chars_per_sec,
        job_overhead_s=dispatcher.overhead_ewma_s,
        max_inflight=max(1, settings.tts_max_inflight),
        cold_start_s=max(settings.eta_cold_start_s, dispatcher.overhead_ewma_s),
        endpoint_idle=idle,
        assemble_s_per_audio_s=speed.s_per_audio_s if speed else DEFAULT_ASSEMBLE_S_PER_AUDIO_S,
        speech_chars_per_sec=settings.eta_speech_chars_per_sec,
    )


async def load_synth_jobs(session: AsyncSession) -> list[SynthJob]:
    """Queued and running ``synth_chapter`` jobs with their chapter's remaining characters.

    Plain columns per job; renders and voices are loaded once per render in a second query
    (materializing ORM entities on every job row cost ~70% of this function with 2,700 jobs).
    """
    rows = (
        await session.execute(
            select(
                Job.id,
                Job.priority,
                Job.created_at,
                Job.status,
                Render.id,
                Book.status,
                Chapter.id,
                Chapter.idx,
                Chapter.char_count,
                ChapterAudio.total_chars,
                ChapterAudio.done_chars,
            )
            .join(Render, Render.id == Job.render_id)
            .join(Book, Book.id == Render.book_id)
            .join(Chapter, Chapter.id == Job.chapter_id)
            .outerjoin(
                ChapterAudio,
                (ChapterAudio.render_id == Job.render_id)
                & (ChapterAudio.chapter_id == Job.chapter_id),
            )
            .where(
                Job.kind == JobKind.SYNTH_CHAPTER,
                Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        )
    ).all()
    render_ids = {row[4] for row in rows}
    renders: dict[uuid.UUID, tuple[Render, str]] = {}
    if render_ids:
        for render, voice in await session.execute(
            select(Render, Voice)
            .join(Voice, Voice.id == Render.voice_id)
            .where(Render.id.in_(render_ids))
        ):
            renders[render.id] = (render, render_voice_key(render, voice))
    jobs: list[SynthJob] = []
    for (
        job_id,
        priority,
        created_at,
        status,
        render_id,
        book_status,
        chapter_id,
        chapter_idx,
        char_count,
        total_chars,
        done_chars,
    ) in rows:
        render, voice_key = renders[render_id]
        jobs.append(
            SynthJob(
                job_id=job_id,
                priority=priority,
                created_at=created_at,
                book_id=render.book_id,
                render_id=render_id,
                chapter_id=chapter_id,
                chapter_idx=chapter_idx,
                total_chars=total_chars if total_chars is not None else (char_count or 0),
                done_chars=done_chars or 0,
                engine=render.engine,
                voice_key=voice_key,
                running=status is JobStatus.RUNNING,
                paused=render.paused,
                cancelled=render.cancelled_at is not None,
                book_status=book_status,
            )
        )
    return jobs


async def load_assembling(session: AsyncSession) -> list[AssemblingChapter]:
    rows = await session.execute(
        select(
            Render.book_id,
            ChapterAudio.render_id,
            ChapterAudio.chapter_id,
            Chapter.idx,
            func.coalesce(ChapterAudio.total_chars, Chapter.char_count, 0),
            ChapterAudio.updated_at,
        )
        .join(Render, Render.id == ChapterAudio.render_id)
        .join(Chapter, Chapter.id == ChapterAudio.chapter_id)
        .where(
            ChapterAudio.status == ChapterAudioStatus.ASSEMBLING,
            Render.cancelled_at.is_(None),
        )
    )
    return [AssemblingChapter(*row) for row in rows]


async def compute_estimate(
    session: AsyncSession,
    settings: Settings,
    now: datetime | None = None,
    *,
    dispatcher: DispatcherState | None = None,
) -> Estimate:
    now = now or utcnow()
    jobs = await load_synth_jobs(session)
    params = await load_params(
        session,
        settings,
        now,
        dispatcher=dispatcher,
        endpoint_busy=any(j.running for j in jobs),
    )
    return estimate(now, jobs, params, await load_assembling(session))
