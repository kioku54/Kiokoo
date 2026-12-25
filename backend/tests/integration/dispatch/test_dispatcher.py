"""Dispatcher handlers (``synth_chapter``, ``voice_preview``) against Postgres and MinIO.

The endpoint is the real handler with the fake engine (``InProcessClient``), wrapped in a spy
that records requests, runs a hook before each call (to pause, cancel, edit text or enqueue a
more urgent job "mid-chapter") and injects endpoint or per-item failures. Jobs run one at a
time through the worker runtime's ``_run_job`` so retry/fail bookkeeping is the real one.
"""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.core.events import Event, EventType, listen
from app.core.storage import Storage
from app.dispatch.client import (
    EndpointRejected,
    EndpointTimeout,
    EndpointUnavailable,
    InProcessClient,
)
from app.dispatch.dispatcher import OVERHEAD_KEY, STATUS_KEY, override_endpoint_client
from app.jobs import queue
from app.jobs.registry import load_handlers
from app.jobs.worker import ROLE_KINDS, Role, Worker
from app.models import (
    ChapterAudio,
    ChapterAudioStatus,
    EngineStats,
    Job,
    JobKind,
    JobStatus,
    Segment,
    SegmentFailure,
    Setting,
)
from app.render.plan import ChapterPlan, load_chapter_plan, voice_preview_key
from app.tts import keys
from app.tts.fake import FakeEngine
from app.tts.handler import WAV_CONTENT_TYPE, SynthHandler
from app.tts.protocol import ItemResult, SynthRequest, SynthResponse
from tests.factories import BookRefs, make_book
from tests.integration.jobs.helpers import chapter_status, get_job

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]
Hook = Callable[[int, SynthRequest], Awaitable[None]]


class SpyClient:
    """Records requests; ``hook(n, req)`` runs before call ``n`` (1-based); ``errors`` are
    raised by the next calls (``forever`` on every call); items whose text contains
    ``fail_text`` fail (without reaching the engine) their first ``fail_times`` times."""

    def __init__(
        self,
        *,
        hook: Hook | None = None,
        errors: list[Exception] | None = None,
        forever: Exception | None = None,
        fail_text: str | None = None,
        fail_times: int = 0,
    ) -> None:
        self.inner = InProcessClient(SynthHandler(FakeEngine()))
        self.requests: list[SynthRequest] = []
        self.hook = hook
        self.errors = list(errors or [])
        self.forever = forever
        self.fail_text = fail_text
        self.fail_left: dict[str, int] = {}
        self.fail_times = fail_times

    @property
    def sent_keys(self) -> list[str]:
        return [item.segment_key for req in self.requests for item in req.items]

    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse:  # noqa: ASYNC109
        self.requests.append(req)
        if self.hook is not None:
            await self.hook(len(self.requests), req)
        if self.errors:
            raise self.errors.pop(0)
        if self.forever is not None:
            raise self.forever
        failing = set()
        for item in req.items:
            if self.fail_text and self.fail_text in item.text:
                left = self.fail_left.setdefault(item.segment_key, self.fail_times)
                if left > 0:
                    self.fail_left[item.segment_key] = left - 1
                    failing.add(item.segment_key)
        good = [i for i in req.items if i.segment_key not in failing]
        results: dict[str, ItemResult] = {}
        chars, gpu = 0, 0.0
        if good:
            res = await self.inner.run(req.model_copy(update={"items": good}), timeout=timeout)
            results = {r.segment_key: r for r in res.results}
            chars, gpu = res.chars, res.gpu_seconds
        merged = [
            results.get(i.segment_key)
            or ItemResult(segment_key=i.segment_key, ok=False, error="synthesis_failed: injected")
            for i in req.items
        ]
        return SynthResponse(results=merged, chars=chars, gpu_seconds=gpu)

    async def aclose(self) -> None:
        await self.inner.aclose()


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "job_heartbeat_interval_s": 0.05,
        "job_backoff_base_s": 0.0,
        "tts_batch_size": 1,
        "tts_backoff_min_s": 0.01,
        "tts_backoff_max_s": 0.02,
        "tts_progress_min_interval_s": 0.0,
    }
    return Settings(**(base | overrides))


async def run_next(sm: SM, storage: Storage, settings: Settings) -> Job:
    """Claim the next dispatcher job and run it like the worker runtime does."""
    kinds = ROLE_KINDS[Role.DISPATCHER]
    job = await queue.claim(sm, kinds, "test")
    assert job is not None
    worker = Worker(
        kinds=kinds, sessionmaker=sm, storage=storage, settings=settings, handlers=load_handlers()
    )
    await worker._run_job(job)
    return await get_job(sm, job.id)


async def enqueue_synth(sm: SM, refs: BookRefs, idx: int = 0, *, priority: int = 100) -> int:
    assert refs.render_id is not None
    chapter_id = refs.chapter_ids[idx]
    async with session_scope(sm) as s:
        job = await queue.enqueue(
            s,
            JobKind.SYNTH_CHAPTER,
            {"render_id": str(refs.render_id), "chapter_id": str(chapter_id)},
            priority=priority,
            render_id=refs.render_id,
            chapter_id=chapter_id,
        )
        return job.id


async def load_plan(sm: SM, refs: BookRefs, idx: int = 0) -> ChapterPlan:
    assert refs.render_id is not None
    async with sm() as s:
        return await load_chapter_plan(s, refs.render_id, refs.chapter_ids[idx])


async def chapter_row(sm: SM, refs: BookRefs, idx: int = 0) -> ChapterAudio:
    async with sm() as s:
        row = await s.get(
            ChapterAudio, {"render_id": refs.render_id, "chapter_id": refs.chapter_ids[idx]}
        )
        assert row is not None
        return row


async def jobs_of(sm: SM, kind: JobKind) -> list[Job]:
    async with sm() as s:
        return list((await s.scalars(select(Job).where(Job.kind == kind))).all())


async def setting(sm: SM, key: str) -> Any:
    async with sm() as s:
        return await s.scalar(select(Setting.value).where(Setting.key == key))


@contextlib.asynccontextmanager
async def capture_events(url: str) -> AsyncIterator[list[Event]]:
    events: list[Event] = []
    connected = asyncio.Event()

    async def run() -> None:
        async for event in listen(url, on_connect=connected.set):
            events.append(event)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(connected.wait(), 5)
        yield events
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def assert_all_cached(storage: Storage, plan: ChapterPlan) -> None:
    for seg in plan.segments:
        head = await asyncio.to_thread(storage.head, seg.cache_key)
        assert head is not None, seg.text_tts
        assert head["ContentType"] == WAV_CONTENT_TYPE


# ---- synth_chapter ----------------------------------------------------------------------------


async def test_full_chapter(db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str):
    sm = db_sessionmaker
    refs = await make_book(sm)
    plan = await load_plan(sm, refs)
    job_id = await enqueue_synth(sm, refs, priority=10)
    spy = SpyClient()

    async with capture_events(migrated_db_url) as events:
        with override_endpoint_client(spy):
            job = await run_next(sm, minio_storage, _settings(tts_batch_size=2))
        await asyncio.sleep(0.3)

    assert job.id == job_id and job.status is JobStatus.DONE
    assert [len(r.items) for r in spy.requests] == [2, 1]
    assert spy.requests[0].voice.voice_key == plan.voice_key
    await assert_all_cached(minio_storage, plan)

    row = await chapter_row(sm, refs)
    assert row.status is ChapterAudioStatus.ASSEMBLING
    assert row.done_chars == row.total_chars == plan.total_chars

    (assemble,) = await jobs_of(sm, JobKind.ASSEMBLE_CHAPTER)
    assert assemble.status is JobStatus.QUEUED and assemble.priority == 10
    assert (assemble.render_id, assemble.chapter_id) == (refs.render_id, refs.chapter_ids[0])
    assert assemble.payload == {
        "render_id": str(refs.render_id),
        "chapter_id": str(plan.chapter_id),
    }

    async with sm() as s:
        stats = await s.get(EngineStats, {"engine": "fake", "voice_key": plan.voice_key})
    assert stats is not None and stats.samples == 2 and stats.chars_per_sec > 0

    progress = [e.data for e in events if e.type is EventType.PROGRESS]
    assert len(progress) == 2
    assert progress[-1] == {
        "book_id": str(refs.book_id),
        "render_id": str(refs.render_id),
        "chapter_id": str(plan.chapter_id),
        "done_chars": plan.total_chars,
        "total_chars": plan.total_chars,
    }
    assert progress[0]["done_chars"] < plan.total_chars
    overhead = await setting(sm, OVERHEAD_KEY)
    assert overhead["samples"] == 2 and overhead["ewma_s"] >= 0


async def test_progress_events_are_throttled(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
):
    sm = db_sessionmaker
    refs = await make_book(sm)
    await enqueue_synth(sm, refs)
    spy = SpyClient()

    async with capture_events(migrated_db_url) as events:
        with override_endpoint_client(spy):
            job = await run_next(sm, minio_storage, _settings(tts_progress_min_interval_s=3600))
        await asyncio.sleep(0.3)

    assert job.status is JobStatus.DONE and len(spy.requests) == 3
    assert len([e for e in events if e.type is EventType.PROGRESS]) == 1


@pytest.mark.parametrize(
    "start",
    [ChapterAudioStatus.STALE, ChapterAudioStatus.SYNTHESIZING],  # re-run after reaper
)
async def test_resume_sends_only_missing_segments(
    db_sessionmaker: SM, minio_storage: Storage, start: ChapterAudioStatus
):
    sm = db_sessionmaker
    refs = await make_book(sm, chapter_status=start)
    plan = await load_plan(sm, refs)
    for seg in (plan.segments[0], plan.segments[2]):
        minio_storage.put_bytes(seg.cache_key, b"RIFF", content_type=WAV_CONTENT_TYPE)
    await enqueue_synth(sm, refs)
    spy = SpyClient()

    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings(tts_batch_size=32))

    assert job.status is JobStatus.DONE
    assert spy.sent_keys == [plan.segments[1].segment_key]
    assert (await chapter_row(sm, refs)).status is ChapterAudioStatus.ASSEMBLING


async def test_concurrent_batches(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    texts = [f"Câu số {i} của chương thử nghiệm." for i in range(7)]
    refs = await make_book(sm, chapters=[texts])
    await enqueue_synth(sm, refs)
    spy = SpyClient()

    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings(tts_batch_size=2, tts_max_inflight=3))

    assert job.status is JobStatus.DONE
    assert sorted(len(r.items) for r in spy.requests) == [1, 2, 2, 2]
    await assert_all_cached(minio_storage, await load_plan(sm, refs))
    row = await chapter_row(sm, refs)
    assert row.status is ChapterAudioStatus.ASSEMBLING and row.done_chars == row.total_chars


async def test_yields_to_a_more_urgent_job(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    refs = await make_book(sm, chapters=[("Một.", "Hai câu.", "Ba câu nữa."), ("Chương hai.",)])
    assert refs.render_id is not None
    plan0 = await load_plan(sm, refs, 0)
    slow = await enqueue_synth(sm, refs, 0, priority=100)

    async def hook(n: int, req: SynthRequest) -> None:
        if n == 1:
            await enqueue_synth(sm, refs, 1, priority=5)

    spy = SpyClient(hook=hook)
    settings = _settings()
    with override_endpoint_client(spy):
        first = await run_next(sm, minio_storage, settings)
        assert first.id == slow and first.status is JobStatus.QUEUED and first.attempts == 0
        assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) == "pending"
        assert len(spy.requests) == 1

        urgent = await run_next(sm, minio_storage, settings)
        assert urgent.id != slow and urgent.status is JobStatus.DONE
        again = await run_next(sm, minio_storage, settings)
        assert again.id == slow and again.status is JobStatus.DONE

    sent0 = [k for k in spy.sent_keys if k in {s.segment_key for s in plan0.segments}]
    assert sorted(sent0) == sorted(s.segment_key for s in plan0.segments)  # each exactly once
    assert (await chapter_row(sm, refs, 0)).status is ChapterAudioStatus.ASSEMBLING


async def test_pause_mid_chapter_then_resume(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    refs = await make_book(sm)
    assert refs.render_id is not None
    job_id = await enqueue_synth(sm, refs)

    async def hook(n: int, req: SynthRequest) -> None:
        if n == 1:
            async with session_scope(sm) as s:
                await queue.pause_book(s, refs.book_id, True)

    spy = SpyClient(hook=hook)
    settings = _settings()
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, settings)
        assert job.status is JobStatus.QUEUED and len(spy.requests) == 1
        assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) == "pending"
        assert await queue.claim(sm, ROLE_KINDS[Role.DISPATCHER], "test") is None

        async with session_scope(sm) as s:
            await queue.pause_book(s, refs.book_id, False)
        job = await run_next(sm, minio_storage, settings)

    assert job.id == job_id and job.status is JobStatus.DONE
    assert len(spy.sent_keys) == len(set(spy.sent_keys)) == 3


async def test_cancel_mid_chapter(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    refs = await make_book(sm)
    assert refs.render_id is not None
    render_id = refs.render_id
    await enqueue_synth(sm, refs)

    async def hook(n: int, req: SynthRequest) -> None:
        async with session_scope(sm) as s:
            await queue.cancel_render(s, render_id)

    spy = SpyClient(hook=hook)
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())

    assert job.status is JobStatus.CANCELLED and len(spy.requests) == 1
    assert await chapter_status(sm, render_id, refs.chapter_ids[0]) == "pending"
    assert await jobs_of(sm, JobKind.ASSEMBLE_CHAPTER) == []


@pytest.mark.parametrize(("fail_times", "requests", "recorded"), [(1, 2, None), (99, 3, 3)])
async def test_item_failures_are_retried_then_skipped(
    db_sessionmaker: SM,
    minio_storage: Storage,
    fail_times: int,
    requests: int,
    recorded: int | None,
):
    sm = db_sessionmaker
    refs = await make_book(sm)
    plan = await load_plan(sm, refs)
    bad = plan.segments[1]
    await enqueue_synth(sm, refs)
    spy = SpyClient(fail_text=bad.text_tts, fail_times=fail_times)

    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings(tts_batch_size=32))

    assert job.status is JobStatus.DONE
    assert len(spy.requests) == requests
    assert [len(r.items) for r in spy.requests[1:]] == [1] * (requests - 1)
    row = await chapter_row(sm, refs)
    assert row.status is ChapterAudioStatus.ASSEMBLING and row.done_chars == plan.total_chars
    async with sm() as s:
        failure = await s.get(
            SegmentFailure, {"render_id": refs.render_id, "segment_key": bad.segment_key}
        )
    if recorded is None:
        assert failure is None
        assert minio_storage.exists(bad.cache_key)
    else:
        assert failure is not None and failure.attempts == recorded
        assert failure.chapter_id == plan.chapter_id and "injected" in (failure.error or "")
        assert not minio_storage.exists(bad.cache_key)

        # A later run of the same chapter skips it instead of sending it again.
        async with session_scope(sm) as s:
            await s.execute(
                update(ChapterAudio)
                .where(ChapterAudio.render_id == refs.render_id)
                .values(status=ChapterAudioStatus.PENDING)
            )
        await enqueue_synth(sm, refs)
        with override_endpoint_client(spy):
            again = await run_next(sm, minio_storage, _settings())
        assert again.status is JobStatus.DONE and len(spy.requests) == requests


async def test_waits_for_gpu_then_succeeds(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    refs = await make_book(sm)
    await enqueue_synth(sm, refs)
    seen: list[Any] = []

    async def hook(n: int, req: SynthRequest) -> None:
        seen.append(await setting(sm, STATUS_KEY))

    spy = SpyClient(
        hook=hook, errors=[EndpointUnavailable("no GPU available"), EndpointTimeout("slow")]
    )
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())

    assert job.status is JobStatus.DONE and job.attempts == 0
    assert seen[0] is None
    assert seen[1]["state"] == "waiting_for_gpu" and "no GPU" in seen[1]["error"]
    assert seen[2]["state"] == "waiting_for_gpu" and "slow" in seen[2]["error"]
    assert seen[1]["since"] == seen[2]["since"]
    assert await setting(sm, STATUS_KEY) == {"state": "ok"}
    assert len(spy.requests) == 2 + 3


async def test_endpoint_down_too_long_fails_the_attempt(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    refs = await make_book(sm)
    assert refs.render_id is not None
    await enqueue_synth(sm, refs)
    spy = SpyClient(forever=EndpointUnavailable("no GPU available"))

    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings(tts_unavailable_max_wait_s=0.05))

    assert job.status is JobStatus.QUEUED and job.attempts == 1
    assert "unavailable" in (job.last_error or "")
    assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) == "pending"
    assert (await setting(sm, STATUS_KEY))["state"] == "waiting_for_gpu"


async def test_endpoint_rejected_fails_the_job(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    refs = await make_book(sm)
    assert refs.render_id is not None
    await enqueue_synth(sm, refs)
    spy = SpyClient(errors=[EndpointRejected("engine_mismatch: wrong version")])

    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())

    assert job.status is JobStatus.FAILED and job.attempts == 1
    assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) == "failed"


async def test_text_edited_mid_run_is_rendered_before_completing(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    refs = await make_book(sm)
    new_text = "Một câu hoàn toàn mới được sửa trong lúc đọc."

    async def hook(n: int, req: SynthRequest) -> None:
        if n == 1:
            async with session_scope(sm) as s:
                await s.execute(
                    update(Segment)
                    .where(Segment.chapter_id == refs.chapter_ids[0], Segment.idx == 2)
                    .values(text_tts=new_text, text_display=new_text)
                )

    await enqueue_synth(sm, refs)
    spy = SpyClient(hook=hook)
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())

    plan = await load_plan(sm, refs)
    assert job.status is JobStatus.DONE
    assert plan.segments[2].text_tts == new_text
    assert spy.sent_keys[-1] == plan.segments[2].segment_key and len(spy.requests) == 4
    await assert_all_cached(minio_storage, plan)
    row = await chapter_row(sm, refs)
    assert row.status is ChapterAudioStatus.ASSEMBLING
    assert row.done_chars == row.total_chars == plan.total_chars


# ---- voice_preview ----------------------------------------------------------------------------


async def test_voice_preview_writes_the_preview_object(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    refs = await make_book(sm, with_render=False, voice_params={"seed": 4})
    voice_id = refs.voice_id
    expected = voice_preview_key(voice_id, keys.voice_key(voice_id, "fake", "1", {"seed": 4}))
    spy = SpyClient()
    settings = _settings()

    async def enqueue_preview() -> None:
        async with session_scope(sm) as s:
            await queue.enqueue(s, JobKind.VOICE_PREVIEW, {"voice_id": str(voice_id)}, priority=0)

    await enqueue_preview()
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, settings)
        assert job.status is JobStatus.DONE
        assert spy.requests[0].items[0].text == settings.voice_preview_text
        head = minio_storage.head(expected)
        assert head is not None and head["ContentType"] == WAV_CONTENT_TYPE
        assert expected.startswith(f"voices/{voice_id}/preview-") and expected.endswith(".wav")

        await enqueue_preview()  # already there: no request
        assert (await run_next(sm, minio_storage, settings)).status is JobStatus.DONE
    assert len(spy.requests) == 1


async def test_voice_preview_unknown_voice_fails(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    async with session_scope(sm) as s:
        await queue.enqueue(s, JobKind.VOICE_PREVIEW, {"voice_id": str(uuid.uuid4())}, priority=0)
    with override_endpoint_client(SpyClient()):
        job = await run_next(sm, minio_storage, _settings())
    assert job.status is JobStatus.FAILED and job.attempts == 1
