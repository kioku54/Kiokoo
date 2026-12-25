"""``assemble_chapter`` (stage 6): segment WAVs -> ``.m4a`` + ``.timings.json`` -> chapter done.

Payload: ``{"render_id", "chapter_id"}``. Steps (architecture Part I §3 stage 6, Part II §6):

1. Load the render plan. A chapter already ``done`` with the same ``chapter_key`` is finished
   (idempotent re-run); any other status but ``assembling`` means the job is obsolete.
2. Download every segment WAV in parallel. A missing WAV whose segment has a
   ``segment_failures`` row (>= ``job_max_attempts`` attempts) becomes silence (G7). Any other
   missing WAV (cache expired, text changed): the chapter goes back to ``pending`` and a new
   ``synth_chapter`` job renders it.
3. Build the audio in a thread (``AudioError`` propagates: the attempt is retried).
4. Upload the m4a and timings under content-addressed names BEFORE the DB transaction, so a
   crash leaves at most an orphaned object (write order, Part II §6).
5. One transaction: chapter ``done``, assembly speed EWMA, job done, ``send_push`` job,
   ``chapter_ready`` (+ ``book_done`` after the last chapter) events. If the chapter's text
   changed while assembling, the chapter is still recorded ``done`` with the audio just built,
   then moved to ``stale`` and re-queued at stale priority.
"""

import asyncio
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

from prometheus_client import Counter, Histogram
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audio import (
    AssemblyItem,
    ChapterAudio,
    build_chapter_audio,
    estimate_duration_ms,
    timings_json_bytes,
)
from app.core.db import session_scope
from app.core.events import Event, EventType
from app.core.logging import get_logger
from app.core.states import transition
from app.core.storage import Storage
from app.eta.accuracy import record_chapter_finished
from app.jobs import priority, queue
from app.jobs.queue import NextJob, PermanentJobError
from app.jobs.registry import JobContext, register
from app.models import ChapterAudio as ChapterAudioRow
from app.models import ChapterAudioStatus, JobKind, Render, SegmentFailure
from app.render.plan import ChapterPlan, PlanNotFound, load_chapter_plan
from app.render.speed import record_assemble_speed
from app.textnorm.segmenter import SegmentKind

log = get_logger(__name__)

ASSEMBLE_SECONDS = Histogram(
    "kioku_assemble_seconds",
    "Processing time of one chapter assembly (concat, loudnorm, encode)",
    buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300),
)
AUDIO_SECONDS = Counter("kioku_audio_seconds", "Seconds of chapter audio assembled")

M4A_CONTENT_TYPE = "audio/mp4"
TIMINGS_CONTENT_TYPE = "application/json"

_CA = ChapterAudioStatus


def _payload_ids(ctx: JobContext) -> tuple[uuid.UUID, uuid.UUID]:
    payload = ctx.job.payload or {}
    try:
        render_id = uuid.UUID(str(payload.get("render_id") or ctx.job.render_id))
        chapter_id = uuid.UUID(str(payload.get("chapter_id") or ctx.job.chapter_id))
    except ValueError as exc:
        raise PermanentJobError(f"invalid payload {payload!r}") from exc
    return render_id, chapter_id


def _chapter_pk(plan: ChapterPlan) -> dict[str, uuid.UUID]:
    return {"render_id": plan.render_id, "chapter_id": plan.chapter_id}


def _download(storage: Storage, keys: Sequence[str], workers: int) -> list[bytes | None]:
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(keys)))) as pool:
        return list(pool.map(storage.get_bytes_or_none, keys))


async def _upload(storage: Storage, plan: ChapterPlan, audio: ChapterAudio) -> None:
    await asyncio.gather(
        asyncio.to_thread(storage.put_bytes, plan.audio_key, audio.m4a, M4A_CONTENT_TYPE),
        asyncio.to_thread(
            storage.put_bytes,
            plan.timings_key,
            timings_json_bytes(audio.timings),
            TIMINGS_CONTENT_TYPE,
        ),
    )


async def _failed_segment_keys(
    session: AsyncSession, plan: ChapterPlan, min_attempts: int
) -> set[str]:
    keys = [s.segment_key for s in plan.segments]
    rows = await session.scalars(
        select(SegmentFailure.segment_key).where(
            SegmentFailure.render_id == plan.render_id,
            SegmentFailure.segment_key.in_(keys),
            SegmentFailure.attempts >= min_attempts,
        )
    )
    return set(rows)


def _id_data(plan: ChapterPlan) -> dict[str, Any]:
    return {
        "book_id": str(plan.book_id),
        "render_id": str(plan.render_id),
        "chapter_id": str(plan.chapter_id),
        "chapter_idx": plan.chapter_idx,
    }


@register(JobKind.ASSEMBLE_CHAPTER)
async def assemble_chapter(ctx: JobContext) -> None:
    settings = ctx.settings
    render_id, chapter_id = _payload_ids(ctx)

    async with ctx.sessionmaker() as session:
        try:
            plan = await load_chapter_plan(session, render_id, chapter_id)
        except PlanNotFound as exc:
            raise PermanentJobError(str(exc)) from exc
        row = await session.get(ChapterAudioRow, {"render_id": render_id, "chapter_id": chapter_id})
        if row is None:
            raise PermanentJobError(f"no chapter_audio for render {render_id} / {chapter_id}")
        if row.status is not _CA.ASSEMBLING:
            # Already done (re-run after a crash) or moved on (stale, failed, ...): nothing to do.
            log.info(
                "assemble.skipped",
                status=row.status,
                same_key=row.chapter_key == plan.chapter_key,
            )
            return
        failed_keys = await _failed_segment_keys(session, plan, settings.job_max_attempts)

    wavs = await asyncio.to_thread(
        _download,
        ctx.storage,
        [s.cache_key for s in plan.segments],
        settings.assemble_download_concurrency,
    )
    missing = [
        s.idx
        for s, wav in zip(plan.segments, wavs, strict=True)
        if wav is None and s.segment_key not in failed_keys
    ]
    if missing:
        await _resynth(ctx, plan, missing)
        return

    items = [
        AssemblyItem(
            idx=s.idx,
            para_idx=s.para_idx,
            kind=cast(SegmentKind, s.kind.value),
            text_display=s.text_display,
            pause_after_ms=s.pause_after_ms,
            wav=wav,
            fallback_ms=estimate_duration_ms(len(s.text_tts)),
        )
        for s, wav in zip(plan.segments, wavs, strict=True)
    ]
    # AudioError (ffmpeg failure, unreadable WAV) is not caught: the attempt is retried.
    audio = await asyncio.to_thread(
        build_chapter_audio,
        items,
        chapter_id=plan.chapter_id,
        chapter_key=plan.chapter_key,
        sample_rate=settings.audio_sample_rate,
    )
    await _upload(ctx.storage, plan, audio)
    await _commit(ctx, plan, audio)

    ASSEMBLE_SECONDS.observe(audio.stats.processing_s)
    AUDIO_SECONDS.inc(audio.stats.audio_s)
    log.info(
        "assemble.done",
        chapter_id=str(plan.chapter_id),
        duration_ms=audio.duration_ms,
        processing_s=round(audio.stats.processing_s, 3),
        failed_idx=audio.failed_idx,
    )


async def _resynth(ctx: JobContext, plan: ChapterPlan, missing: list[int]) -> None:
    """Segment WAVs are gone (cache expired or text changed): render the chapter again."""
    log.warning("assemble.segments_missing", chapter_id=str(plan.chapter_id), missing=missing)
    async with session_scope(ctx.sessionmaker) as session:
        await transition(session, ChapterAudioRow, _chapter_pk(plan), _CA.PENDING)
        await queue.enqueue_unique(
            session,
            JobKind.SYNTH_CHAPTER,
            {"render_id": str(plan.render_id), "chapter_id": str(plan.chapter_id)},
            priority=ctx.job.priority,
            render_id=plan.render_id,
            chapter_id=plan.chapter_id,
        )
        await queue.complete(session, ctx.job)


async def _commit(ctx: JobContext, plan: ChapterPlan, audio: ChapterAudio) -> None:
    job = ctx.job
    async with session_scope(ctx.sessionmaker) as session:
        # Serialize chapter completions of one render so exactly one sees the book done.
        await session.execute(
            select(Render.id).where(Render.id == plan.render_id).with_for_update()
        )
        fresh = await load_chapter_plan(session, plan.render_id, plan.chapter_id)
        await transition(
            session,
            ChapterAudioRow,
            _chapter_pk(plan),
            _CA.DONE,
            extra_values={
                "audio_key": plan.audio_key,
                "timings_key": plan.timings_key,
                "duration_ms": audio.duration_ms,
                "chapter_key": plan.chapter_key,
                "total_chars": plan.total_chars,
                "done_chars": plan.total_chars,
            },
        )
        # ETA accuracy (G5, M1.10): predicted vs actual time of this chapter -> eta_samples.
        await record_chapter_finished(session, plan.render_id, plan.chapter_id)
        stale = fresh.chapter_key != plan.chapter_key
        if stale:
            # Text edited during assembly: keep the audio just built (playable), re-render.
            log.info("assemble.stale", chapter_id=str(plan.chapter_id))
            await transition(session, ChapterAudioRow, _chapter_pk(plan), _CA.STALE)
            await queue.enqueue_unique(
                session,
                JobKind.SYNTH_CHAPTER,
                {"render_id": str(plan.render_id), "chapter_id": str(plan.chapter_id)},
                priority=priority.stale(plan.chapter_idx),
                render_id=plan.render_id,
                chapter_id=plan.chapter_id,
            )

        not_done = await session.scalar(
            select(func.count())
            .select_from(ChapterAudioRow)
            .where(ChapterAudioRow.render_id == plan.render_id, ChapterAudioRow.status != _CA.DONE)
        )
        book_done = not_done == 0
        milestone = "book_done" if book_done else "first_chapter" if plan.chapter_idx == 0 else None

        await record_assemble_speed(
            session,
            processing_s=audio.stats.processing_s,
            audio_s=audio.stats.audio_s,
            alpha=ctx.settings.assemble_speed_ewma_alpha,
        )

        ids = _id_data(plan)
        events = [
            Event(
                EventType.CHAPTER_READY,
                ids | {"duration_ms": audio.duration_ms, "chapter_key": plan.chapter_key},
            )
        ]
        if book_done:
            events.append(
                Event(
                    EventType.BOOK_DONE, {"book_id": ids["book_id"], "render_id": ids["render_id"]}
                )
            )
        push = NextJob(
            JobKind.SEND_PUSH,
            ids | {"milestone": milestone},
            priority=job.priority,
            render_id=plan.render_id,
            chapter_id=plan.chapter_id,
        )
        await queue.complete(session, job, next_jobs=[push], events=events)
