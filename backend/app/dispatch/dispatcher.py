"""Dispatcher: render a chapter's uncached segments on the TTS endpoint (architecture Part II §4,
diagram 07, stage 5 of diagram 03).

``synth_chapter`` (payload ``{"render_id", "chapter_id"}``):

1. Load the chapter plan (keys come only from :mod:`app.render.plan`) and move
   ``chapter_audio`` ``pending|stale -> synthesizing`` (a re-run after a yield or the reaper
   finds it ``synthesizing`` or ``pending`` and simply continues).
2. HEAD every segment's cache object in parallel: MinIO is the source of truth (the 30-day
   lifecycle may have deleted cached WAVs). Segments in ``segment_failures`` with
   ``attempts >= tts_segment_max_attempts`` are skipped: they become silence at assembly (G7).
3. Send the missing ones in batches of ``tts_batch_size``, at most ``tts_max_inflight`` at
   once. After each batch, in one short transaction: ``done_chars``, the ``engine_stats`` EWMA,
   ``segment_failures`` for failed items, a throttled ``progress`` event, endpoint status and
   overhead. Then stop if the render was paused or cancelled, on shutdown, or when a more
   urgent dispatcher job waits (``yield_back``; cached segments are never re-sent).
4. Failed items are retried in later rounds of the same run until the attempt limit.
5. Reload the plan: if the text changed meanwhile (``chapter_key`` differs), render the new
   segments too. Then, in one transaction: ``synthesizing -> assembling``,
   ``done_chars = total_chars``, job done, ``assemble_chapter`` queued at the same priority.

Endpoint errors: ``EndpointUnavailable``/``EndpointTimeout`` are retried inside the job with
exponential backoff (``tts_backoff_min_s`` -> ``tts_backoff_max_s``) while the
``dispatcher.status`` setting says ``waiting_for_gpu``; after ``tts_unavailable_max_wait_s``
the attempt fails normally (job retry with backoff). ``EndpointRejected`` fails the job (e.g.
``quota_exceeded`` / ``auth_failed`` from ElevenLabs: never silence); its code leads the job's
``last_error``, and the ``synth_chapter`` final-failure hook emits ``render_failed``.

``settings`` rows written here (read by the API, M1.9, and the ETA, M1.10):

* ``dispatcher.status``: ``{"state": "ok"}`` or
  ``{"state": "waiting_for_gpu", "since": <iso8601>, "error": <text>}``;
* ``dispatcher.overhead_s``: ``{"ewma_s", "samples", "last_s", "at"}``: request wall time
  minus ``gpu_seconds`` (platform queueing, cold start, uploads), EWMA with alpha 0.2.

Endpoint client: :func:`get_endpoint_client` builds one per process from the settings
(``tts_endpoint_kind``); tests swap it with :func:`override_endpoint_client`.
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from prometheus_client import Counter, Gauge
from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.core.events import Event, EventType, notify_event
from app.core.logging import get_logger
from app.core.states import transition
from app.core.storage import Storage
from app.dispatch.client import (
    EndpointClient,
    EndpointRejected,
    EndpointTimeout,
    EndpointUnavailable,
    make_endpoint_client,
)
from app.eta.accuracy import mark_synth_started
from app.jobs import queue
from app.jobs.queue import LeaseLost, NextJob, PermanentJobError
from app.jobs.registry import JobContext, StopReason
from app.jobs.worker import ROLE_KINDS, Role
from app.models import (
    ChapterAudio,
    ChapterAudioStatus,
    EngineStats,
    Job,
    JobKind,
    SegmentFailure,
    Setting,
    Voice,
)
from app.render.plan import ChapterPlan, PlannedSegment, PlanNotFound, load_chapter_plan
from app.tts.handler import WAV_CONTENT_TYPE
from app.tts.protocol import SynthItem, SynthRequest, SynthResponse, VoiceSpec

log = get_logger(__name__)

STATUS_KEY = "dispatcher.status"
OVERHEAD_KEY = "dispatcher.overhead_s"
EWMA_ALPHA = 0.2
PREEMPTED = "preempted"  # stop decision: a more urgent dispatcher job is waiting

TTS_CHARS = Counter("kioku_tts_chars", "Characters synthesized by the TTS endpoint", ["engine"])
TTS_RATE = Gauge("kioku_tts_chars_per_second", "chars / gpu_seconds of the last batch", ["engine"])
TTS_RTF = Gauge("kioku_tts_rtf", "gpu_seconds / audio seconds of the last batch", ["engine"])
TTS_SEGMENT_FAILURES = Counter(
    "kioku_tts_segment_failures", "Segments the endpoint failed to render", ["engine", "error"]
)
DISPATCHER_WAITING = Gauge(
    "kioku_dispatcher_waiting_for_gpu", "1 while the dispatcher waits for the TTS endpoint"
)

# ---- Endpoint client --------------------------------------------------------------------------

_client: EndpointClient | None = None
_override: EndpointClient | None = None


def get_endpoint_client(settings: Settings) -> EndpointClient:
    """The process-wide endpoint client (or the test override)."""
    global _client
    if _override is not None:
        return _override
    if _client is None:
        _client = make_endpoint_client(settings)
    return _client


@contextlib.contextmanager
def override_endpoint_client(client: EndpointClient) -> Iterator[EndpointClient]:
    """Make the dispatcher handlers use ``client`` inside the ``with`` block (tests)."""
    global _override
    previous, _override = _override, client
    try:
        yield client
    finally:
        _override = previous


# ---- Endpoint calls with backoff --------------------------------------------------------------


@dataclass(frozen=True)
class EndpointResult:
    response: SynthResponse
    wall_s: float  # duration of the successful call


def presign_expiry_s(settings: Settings) -> int:
    return int(max(3600.0, 2 * settings.tts_request_timeout_s))


async def call_endpoint(
    ctx: JobContext, client: EndpointClient, build: Callable[[], SynthRequest]
) -> EndpointResult | StopReason:
    """Send one request, retrying unavailability/timeouts with backoff.

    ``build`` is called per attempt so presigned URLs are always fresh. Returns the stop reason
    if the job must stop while waiting. Raises :class:`PermanentJobError` when the endpoint
    rejects the request and ``EndpointUnavailable`` after ``tts_unavailable_max_wait_s``.
    """
    settings = ctx.settings
    delay = settings.tts_backoff_min_s
    first_error_at: float | None = None
    since = datetime.now(UTC)
    while True:
        started = time.monotonic()
        try:
            res = await client.run(build(), timeout=settings.tts_request_timeout_s)
        except EndpointRejected as exc:
            raise rejected_error(exc) from exc
        except (EndpointUnavailable, EndpointTimeout) as exc:
            now = time.monotonic()
            if first_error_at is None:
                first_error_at, since = now, datetime.now(UTC)
            waited = now - first_error_at
            error = f"{type(exc).__name__}: {exc}"[:500]
            DISPATCHER_WAITING.set(1)
            await _set_status(
                ctx.sessionmaker,
                {"state": "waiting_for_gpu", "since": since.isoformat(), "error": error},
            )
            log.warning("dispatcher.waiting_for_gpu", error=error, waited_s=round(waited, 1))
            if waited >= settings.tts_unavailable_max_wait_s:
                prefix = f"{exc.code}: " if exc.code else ""
                raise EndpointUnavailable(
                    f"{prefix}TTS endpoint unavailable for {waited:.0f}s: {exc}", code=exc.code
                ) from exc
            reason = await _sleep_unless_stopped(ctx, delay)
            if reason is not None:
                return reason
            delay = min(delay * 2, settings.tts_backoff_max_s)
            continue
        DISPATCHER_WAITING.set(0)
        return EndpointResult(res, time.monotonic() - started)


def rejected_error(exc: EndpointRejected) -> PermanentJobError:
    """The job error for a rejected request. It starts with the request error code (e.g.
    ``quota_exceeded: ...``) so :mod:`app.processing.status` can show why the render stopped."""
    prefix = f"{exc.code}: " if exc.code else ""
    return PermanentJobError(f"{prefix}TTS endpoint rejected the request: {exc}")


async def _sleep_unless_stopped(ctx: JobContext, seconds: float) -> StopReason | None:
    await ctx.heartbeat()
    deadline = time.monotonic() + seconds
    while True:
        reason = await ctx.stop_reason()
        left = deadline - time.monotonic()
        if reason is not None or left <= 0:
            return reason
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(ctx.shutdown.wait(), min(left, 1.0))


async def _set_status(sm: async_sessionmaker[AsyncSession], value: dict[str, Any]) -> None:
    async with session_scope(sm) as s:
        await s.execute(_upsert_setting(STATUS_KEY, value))


def _upsert_setting(key: str, value: dict[str, Any]) -> Any:
    ins = pg_insert(Setting).values(key=key, value=value)
    return ins.on_conflict_do_update(
        index_elements=[Setting.key], set_={"value": ins.excluded.value, "updated_at": func.now()}
    )


_OVERHEAD_SQL = text(
    """
    INSERT INTO settings (key, value)
    VALUES (:key, jsonb_build_object('ewma_s', CAST(:x AS float8), 'samples', 1,
                                     'last_s', CAST(:x AS float8), 'at', now()))
    ON CONFLICT (key) DO UPDATE SET
      value = jsonb_build_object(
        'ewma_s', CASE WHEN settings.value->>'ewma_s' IS NULL THEN CAST(:x AS float8)
                       ELSE (1 - CAST(:alpha AS float8)) * (settings.value->>'ewma_s')::float8
                            + CAST(:alpha AS float8) * CAST(:x AS float8) END,
        'samples', COALESCE((settings.value->>'samples')::int, 0) + 1,
        'last_s', CAST(:x AS float8),
        'at', now()),
      updated_at = now()
    """
)


async def record_endpoint_success(session: AsyncSession, result: EndpointResult) -> None:
    """Clear ``waiting_for_gpu`` and update the request overhead EWMA."""
    await session.execute(
        update(Setting)
        .where(Setting.key == STATUS_KEY, Setting.value["state"].astext.is_distinct_from("ok"))
        .values(value={"state": "ok"}, updated_at=func.now())
    )
    overhead = max(0.0, result.wall_s - result.response.gpu_seconds)
    await session.execute(_OVERHEAD_SQL, {"key": OVERHEAD_KEY, "x": overhead, "alpha": EWMA_ALPHA})


# ---- Progress throttle ------------------------------------------------------------------------

_last_progress: dict[uuid.UUID, float] = {}


def _progress_due(book_id: uuid.UUID, min_interval_s: float) -> bool:
    now = time.monotonic()
    last = _last_progress.get(book_id)
    if last is not None and now - last < min_interval_s:
        return False
    _last_progress[book_id] = now
    return True


# ---- synth_chapter ----------------------------------------------------------------------------


def _parse_uuid(payload: dict[str, Any], name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(payload[name]))
    except (KeyError, ValueError) as exc:
        raise PermanentJobError(f"payload.{name} must be a UUID") from exc


async def find_missing(
    storage: Storage, segments: Sequence[PlannedSegment], concurrency: int
) -> list[PlannedSegment]:
    """Segments whose cache object does not exist (HEAD in parallel threads), in order."""
    if not segments:
        return []

    def check() -> list[bool]:
        with ThreadPoolExecutor(max_workers=min(concurrency, len(segments))) as pool:
            return list(pool.map(lambda seg: storage.exists(seg.cache_key), segments))

    exists = await asyncio.to_thread(check)
    return [seg for seg, ok in zip(segments, exists, strict=True) if not ok]


async def synth_chapter(ctx: JobContext, client: EndpointClient) -> None:
    payload = ctx.job.payload
    run = _ChapterSynth(
        ctx, client, _parse_uuid(payload, "render_id"), _parse_uuid(payload, "chapter_id")
    )
    await run.run()


class _ChapterSynth:
    def __init__(
        self, ctx: JobContext, client: EndpointClient, render_id: uuid.UUID, chapter_id: uuid.UUID
    ) -> None:
        self.ctx = ctx
        self.client = client
        self.settings = ctx.settings
        self.sm = ctx.sessionmaker
        self.render_id = render_id
        self.chapter_id = chapter_id
        self.pk = {"render_id": render_id, "chapter_id": chapter_id}
        self.ref_audio_key: str | None = None
        self.ref_transcript: str | None = None
        # Per plan pass: segment keys still to render, and failure counts from segment_failures.
        self.missing: set[str] = set()
        self.attempts: dict[str, int] = {}

    async def run(self) -> None:
        plan = await self._load_plan()
        if not await self._start(plan):
            return
        while True:
            if not await self._render(plan):
                return
            latest = await self._load_plan()
            if latest.chapter_key == plan.chapter_key:
                break
            log.info("synth.plan_changed", chapter_id=str(self.chapter_id))
            plan = latest
        decision = await self._stop_decision(final=True)
        if decision is not None:
            await self._stop(decision)
            return
        await self._finish(plan)

    # ---- steps -------------------------------------------------------------------------

    async def _load_plan(self) -> ChapterPlan:
        async with self.sm() as s:
            try:
                plan = await load_chapter_plan(s, self.render_id, self.chapter_id)
            except PlanNotFound as exc:
                raise PermanentJobError(str(exc)) from exc
            voice = await s.get(Voice, plan.voice_id)
        if voice is not None:
            self.ref_audio_key, self.ref_transcript = voice.ref_audio_key, voice.ref_transcript
        return plan

    async def _start(self, plan: ChapterPlan) -> bool:
        """Move the chapter to ``synthesizing``. False if there is nothing left to do."""
        _C = ChapterAudioStatus
        async with session_scope(self.sm) as s:
            status = await s.scalar(
                select(ChapterAudio.status)
                .where(
                    ChapterAudio.render_id == self.render_id,
                    ChapterAudio.chapter_id == self.chapter_id,
                )
                .with_for_update()
            )
            if status is None:
                raise PermanentJobError(f"no chapter_audio row for {self.pk}")
            if status in (_C.ASSEMBLING, _C.DONE):
                log.info("synth.already_synthesized", status=status, **self._log_ids())
                return False
            if status is _C.FAILED:  # job retried by hand: retry the chapter too
                await transition(s, ChapterAudio, self.pk, _C.PENDING)
            values = {"total_chars": plan.total_chars}
            if status is _C.SYNTHESIZING:
                await s.execute(self._chapter_update().values(**values))
            else:
                await transition(s, ChapterAudio, self.pk, _C.SYNTHESIZING, extra_values=values)
            # ETA accuracy (G5, M1.10): stamp start + predicted ready time on the first claim.
            await mark_synth_started(s, self.settings, plan)
        return True

    async def _render(self, plan: ChapterPlan) -> bool:
        """Render every missing segment of ``plan``. False if the job was stopped."""
        by_key: dict[str, PlannedSegment] = {}
        for seg in plan.segments:
            if seg.chars:
                by_key.setdefault(seg.segment_key, seg)
        self.attempts = await self._load_attempts(list(by_key))
        limit = self.settings.tts_segment_max_attempts
        candidates = [seg for k, seg in by_key.items() if self.attempts.get(k, 0) < limit]
        missing = await find_missing(
            self.ctx.storage, candidates, self.settings.tts_head_concurrency
        )
        self.missing = {seg.segment_key for seg in missing}
        async with session_scope(self.sm) as s:
            await s.execute(
                self._chapter_update().values(
                    total_chars=plan.total_chars, done_chars=self._done_chars(plan)
                )
            )
        log.info(
            "synth.plan",
            segments=len(plan.segments),
            missing=len(self.missing),
            skipped=len(by_key) - len(candidates),
            **self._log_ids(),
        )

        todo = [seg.segment_key for seg in missing]
        while todo:
            decision = await self._send_round(plan, by_key, todo)
            if decision is not None:
                await self._stop(decision)
                return False
            todo = [k for k in todo if k in self.missing]
        return True

    async def _send_round(
        self, plan: ChapterPlan, by_key: dict[str, PlannedSegment], todo: list[str]
    ) -> str | None:
        """Send ``todo`` in batches (up to ``tts_max_inflight`` at once). Returns a stop
        decision, taken after the in-flight batches have finished."""
        size = max(1, self.settings.tts_batch_size)
        batches = iter([todo[i : i + size] for i in range(0, len(todo), size)])
        max_inflight = max(1, self.settings.tts_max_inflight)
        inflight: set[asyncio.Task[EndpointResult | StopReason]] = set()
        decision: str | None = None
        try:
            while True:
                while decision is None and len(inflight) < max_inflight:
                    batch = next(batches, None)
                    if batch is None:
                        break
                    inflight.add(asyncio.create_task(self._send(plan, by_key, batch)))
                if not inflight:
                    return decision
                done, inflight = await asyncio.wait(inflight, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    out = task.result()
                    if isinstance(out, EndpointResult):
                        await self._record(plan, out)
                    elif decision is None:
                        decision = out
                if decision is None and self.missing:
                    decision = await self._stop_decision()
        finally:
            for task in inflight:
                task.cancel()
            await asyncio.gather(*inflight, return_exceptions=True)

    async def _send(
        self, plan: ChapterPlan, by_key: dict[str, PlannedSegment], batch: list[str]
    ) -> EndpointResult | StopReason:
        storage = self.ctx.storage
        expires = presign_expiry_s(self.settings)

        def build() -> SynthRequest:
            ref_url = (
                storage.presign_get(self.ref_audio_key, expires) if self.ref_audio_key else None
            )
            return SynthRequest(
                engine=plan.engine,
                engine_version=plan.engine_version,
                voice=VoiceSpec(
                    voice_key=plan.voice_key,
                    params=plan.voice_params,
                    ref_audio_url=ref_url,
                    ref_transcript=self.ref_transcript,
                ),
                items=[
                    SynthItem(
                        segment_key=key,
                        text=by_key[key].text_tts,
                        put_url=storage.presign_put(
                            by_key[key].cache_key, expires, content_type=WAV_CONTENT_TYPE
                        ),
                    )
                    for key in batch
                ],
            )

        return await call_endpoint(self.ctx, self.client, build)

    async def _record(self, plan: ChapterPlan, result: EndpointResult) -> None:
        """Bookkeeping after one batch, in one short transaction."""
        res = result.response
        ok = [r.segment_key for r in res.results if r.ok]
        failed = {r.segment_key: r.error or "unknown" for r in res.results if not r.ok}
        self.missing.difference_update(ok)
        limit = self.settings.tts_segment_max_attempts
        progress: Event | None = None
        async with session_scope(self.sm) as s:
            if failed:
                for key, attempts in await self._add_failures(s, failed):
                    self.attempts[key] = attempts
                    if attempts >= limit:
                        self.missing.discard(key)
                        log.warning("synth.segment_skipped", segment_key=key, error=failed[key])
            recovered = [k for k in ok if k in self.attempts]
            if recovered:
                await s.execute(
                    delete(SegmentFailure).where(
                        SegmentFailure.render_id == self.render_id,
                        SegmentFailure.segment_key.in_(recovered),
                    )
                )
                for key in recovered:
                    del self.attempts[key]
            done_chars = self._done_chars(plan)
            await s.execute(self._chapter_update().values(done_chars=done_chars))
            if res.chars > 0 and res.gpu_seconds > 0:
                await s.execute(_engine_stats_upsert(plan, res.chars / res.gpu_seconds))
            await record_endpoint_success(s, result)
            if _progress_due(plan.book_id, self.settings.tts_progress_min_interval_s):
                progress = Event(
                    EventType.PROGRESS,
                    {
                        "book_id": str(plan.book_id),
                        "render_id": str(self.render_id),
                        "chapter_id": str(self.chapter_id),
                        "done_chars": done_chars,
                        "total_chars": plan.total_chars,
                    },
                )
                await notify_event(s, progress)

        TTS_CHARS.labels(plan.engine).inc(res.chars)
        if res.gpu_seconds > 0:
            TTS_RATE.labels(plan.engine).set(res.chars / res.gpu_seconds)
            audio_s = sum(r.duration_ms or 0 for r in res.results if r.ok) / 1000
            if audio_s > 0:
                TTS_RTF.labels(plan.engine).set(res.gpu_seconds / audio_s)
        for error in failed.values():
            TTS_SEGMENT_FAILURES.labels(plan.engine, error.split(":", 1)[0]).inc()
        log.info(
            "synth.batch",
            ok=len(ok),
            failed=len(failed),
            chars=res.chars,
            gpu_s=round(res.gpu_seconds, 2),
            wall_s=round(result.wall_s, 2),
            done_chars=done_chars,
            total_chars=plan.total_chars,
            **self._log_ids(),
        )

    async def _add_failures(
        self, s: AsyncSession, failed: dict[str, str]
    ) -> Sequence[tuple[str, int]]:
        ins = pg_insert(SegmentFailure).values(
            [
                {
                    "render_id": self.render_id,
                    "segment_key": key,
                    "chapter_id": self.chapter_id,
                    "error": error[:1000],
                    "attempts": 1,
                }
                for key, error in failed.items()
            ]
        )
        stmt = ins.on_conflict_do_update(
            index_elements=[SegmentFailure.render_id, SegmentFailure.segment_key],
            set_={
                "attempts": SegmentFailure.attempts + 1,
                "error": ins.excluded.error,
                "chapter_id": ins.excluded.chapter_id,
                "at": func.now(),
            },
        ).returning(SegmentFailure.segment_key, SegmentFailure.attempts)
        return [(k, a) for k, a in await s.execute(stmt)]

    async def _stop_decision(self, *, final: bool = False) -> str | None:
        """Why the job should stop now, or None. ``final``: only before finishing, where a
        shutdown or a more urgent job is not a reason to drop a finished chapter."""
        reason = await self.ctx.stop_reason()
        if reason is not None and not (final and reason is StopReason.SHUTDOWN):
            return reason
        if final:
            return None
        async with self.sm() as s:
            if await queue.has_higher_priority_than(s, self.ctx.job, ROLE_KINDS[Role.DISPATCHER]):
                return PREEMPTED
        return None

    async def _stop(self, decision: str) -> None:
        if decision != StopReason.LEASE_LOST:
            try:
                async with session_scope(self.sm) as s:
                    if decision == StopReason.CANCELLED:
                        await queue.mark_cancelled(s, self.ctx.job)
                    else:  # paused, shutdown, preempted: the chapter goes back to pending
                        await queue.yield_back(s, self.ctx.job)
            except LeaseLost:
                pass
        log.info("synth.stopped", reason=decision, remaining=len(self.missing), **self._log_ids())

    async def _finish(self, plan: ChapterPlan) -> None:
        job = self.ctx.job
        try:
            async with session_scope(self.sm) as s:
                priority = await s.scalar(
                    select(Job.priority).where(Job.id == job.id).with_for_update()
                )
                ids = {"render_id": str(self.render_id), "chapter_id": str(self.chapter_id)}
                await queue.complete(
                    s,
                    job,
                    next_jobs=[
                        NextJob(
                            JobKind.ASSEMBLE_CHAPTER,
                            ids,
                            priority=job.priority if priority is None else priority,
                            render_id=self.render_id,
                            chapter_id=self.chapter_id,
                            unique=True,
                        )
                    ],
                )
                await transition(
                    s,
                    ChapterAudio,
                    self.pk,
                    ChapterAudioStatus.ASSEMBLING,
                    extra_values={"done_chars": plan.total_chars, "total_chars": plan.total_chars},
                )
        except LeaseLost:
            log.warning("synth.finish_lease_lost", **self._log_ids())
            return
        log.info("synth.done", chars=plan.total_chars, **self._log_ids())

    # ---- helpers -----------------------------------------------------------------------

    async def _load_attempts(self, keys: list[str]) -> dict[str, int]:
        if not keys:
            return {}
        async with self.sm() as s:
            rows = await s.execute(
                select(SegmentFailure.segment_key, SegmentFailure.attempts).where(
                    SegmentFailure.render_id == self.render_id,
                    SegmentFailure.segment_key.in_(keys),
                )
            )
            return {k: a for k, a in rows}

    def _done_chars(self, plan: ChapterPlan) -> int:
        remaining = sum(s.chars for s in plan.segments if s.segment_key in self.missing)
        return plan.total_chars - remaining

    def _chapter_update(self) -> Any:
        return update(ChapterAudio).where(
            ChapterAudio.render_id == self.render_id, ChapterAudio.chapter_id == self.chapter_id
        )

    def _log_ids(self) -> dict[str, str]:
        return {"render_id": str(self.render_id), "chapter_id": str(self.chapter_id)}


def _engine_stats_upsert(plan: ChapterPlan, rate: float) -> Any:
    """EWMA of chars/gpu_second per (engine, voice_key); the first sample sets it."""
    ins = pg_insert(EngineStats).values(
        engine=plan.engine, voice_key=plan.voice_key, chars_per_sec=rate, samples=1
    )
    return ins.on_conflict_do_update(
        index_elements=[EngineStats.engine, EngineStats.voice_key],
        set_={
            "chars_per_sec": case(
                (EngineStats.samples == 0, ins.excluded.chars_per_sec),
                else_=(1 - EWMA_ALPHA) * EngineStats.chars_per_sec
                + EWMA_ALPHA * ins.excluded.chars_per_sec,
            ),
            "samples": EngineStats.samples + 1,
            "updated_at": func.now(),
        },
    )
