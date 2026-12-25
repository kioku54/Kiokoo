"""``app.jobs.queue`` against a real Postgres."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.core.events import Event, EventType, listen
from app.jobs import priority, queue
from app.jobs.queue import LeaseLost, NextJob
from app.models import ChapterAudioStatus, Job, JobKind, JobStatus, Render

from .helpers import add_job, chapter_status, get_job, make_render

pytestmark = pytest.mark.integration

KINDS = [JobKind.SEND_PUSH]
SM = async_sessionmaker[AsyncSession]


async def _claim_all(sm: SM, kinds: list[JobKind] = KINDS) -> list[int]:
    ids: list[int] = []
    while (job := await queue.claim(sm, kinds, "t")) is not None:
        ids.append(job.id)
    return ids


async def _set(sm: SM, job_id: int, **values: object) -> None:
    async with session_scope(sm) as s:
        await s.execute(update(Job).where(Job.id == job_id).values(**values))


# ---- claim ------------------------------------------------------------------------------------


async def test_claim_order_priority_then_created_at(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    a = await add_job(sm, priority=priority.background(3))
    b = await add_job(sm, priority=priority.OPEN_CHAPTER)
    c = await add_job(sm, priority=priority.background(3))
    d = await add_job(sm, priority=priority.OPEN_CHAPTER)
    e = await add_job(sm, priority=priority.LOOKAHEAD)

    job = await queue.claim(sm, KINDS, "t")
    assert job is not None and job.id == b
    assert job.status is JobStatus.RUNNING and job.attempts == 0
    assert job.locked_at is not None and job.heartbeat_at == job.locked_at
    assert await _claim_all(sm) == [d, e, a, c]


async def test_claim_filters(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    paused = await make_render(sm)
    cancelled = await make_render(sm)
    live = await make_render(sm)
    await add_job(sm, priority=0, render_id=paused.render_id)
    await add_job(sm, priority=0, render_id=cancelled.render_id)
    await add_job(sm, priority=0, run_after=datetime.now(UTC) + timedelta(hours=1))
    await add_job(sm, JobKind.PARSE_BOOK, priority=0)  # other kind
    ok_render = await add_job(sm, priority=5, render_id=live.render_id)
    ok_plain = await add_job(sm, priority=6)
    async with session_scope(sm) as s:
        await queue.pause_book(s, paused.book_id, True)
        await queue.cancel_render(s, cancelled.render_id)

    assert await _claim_all(sm) == [ok_render, ok_plain]


async def test_claim_uses_partial_index(db_sessionmaker: SM) -> None:
    async with db_sessionmaker() as s, s.begin():
        await s.execute(text("SET LOCAL enable_seqscan = off"))
        stmt = (
            select(Job.id)
            .where(queue.claimable(KINDS))
            .order_by(Job.priority, Job.created_at, Job.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        compiled = stmt.compile(s.bind, compile_kwargs={"literal_binds": True})
        plan = "\n".join((await s.execute(text(f"EXPLAIN {compiled}"))).scalars())
    assert "ix_jobs_queued_priority_created_at" in plan, plan


async def test_concurrent_claimers_claim_each_job_once(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    async with session_scope(sm) as s:
        for i in range(200):
            await queue.enqueue(s, JobKind.SEND_PUSH, {"i": i}, priority=i % 7)

    async def claimer(name: str) -> list[int]:
        ids: list[int] = []
        while (job := await queue.claim(sm, KINDS, name)) is not None:
            ids.append(job.id)
            await asyncio.sleep(0)
        return ids

    results = await asyncio.gather(*(claimer(f"w{i}") for i in range(8)))
    claimed = [job_id for ids in results for job_id in ids]
    assert len(claimed) == 200
    assert len(set(claimed)) == 200
    assert sum(1 for ids in results if ids) > 1  # really concurrent
    async with sm() as s:
        statuses = (await s.execute(select(Job.status, func.count()).group_by(Job.status))).all()
    assert statuses == [(JobStatus.RUNNING, 200)]


# ---- complete / events ------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def _listener(url: str):
    received: asyncio.Queue[Event] = asyncio.Queue()
    connected = asyncio.Event()

    async def run() -> None:
        async for event in listen(url, on_connect=connected.set):
            received.put_nowait(event)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(connected.wait(), 5)
        yield received
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_complete_is_atomic_with_next_jobs_and_notify(
    db_sessionmaker: SM, migrated_db_url: str
) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm)
    chapter_id = refs.chapter_ids[0]
    await add_job(
        sm, JobKind.SYNTH_CHAPTER, render_id=refs.render_id, chapter_id=chapter_id, priority=7
    )
    job = await queue.claim(sm, [JobKind.SYNTH_CHAPTER], "t")
    assert job is not None
    next_job = NextJob(
        JobKind.ASSEMBLE_CHAPTER,
        {"chapter_id": str(chapter_id)},
        priority=job.priority,
        render_id=refs.render_id,
        chapter_id=chapter_id,
        unique=True,
    )
    event = Event(EventType.CHAPTER_READY, {"chapter_id": str(chapter_id), "duration_ms": 1})

    async with _listener(migrated_db_url) as received:
        # Rollback: nothing is visible and no event is delivered.
        with pytest.raises(RuntimeError):
            async with session_scope(sm) as s:
                await queue.complete(s, job, next_jobs=[next_job], events=[event])
                raise RuntimeError("boom")
        await asyncio.sleep(0.3)
        assert received.empty()
        assert (await get_job(sm, job.id)).status is JobStatus.RUNNING

        # Commit: the event arrives only after the commit.
        async with session_scope(sm) as s:
            await queue.complete(s, job, next_jobs=[next_job], events=[event])
            await asyncio.sleep(0.3)
            assert received.empty()
        got = await asyncio.wait_for(received.get(), 5)
        assert got == event

    assert (await get_job(sm, job.id)).status is JobStatus.DONE
    async with sm() as s:
        stmt = select(Job).where(Job.kind == JobKind.ASSEMBLE_CHAPTER)
        nxt = (await s.execute(stmt)).scalar_one()
    assert (nxt.status, nxt.priority, nxt.chapter_id) == (JobStatus.QUEUED, 7, chapter_id)


# ---- fail / yield / heartbeat / lease ---------------------------------------------------------


async def test_fail_backoff_then_failed(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    job_id = await add_job(sm)
    expected_delays = [30, 60]
    for attempt, delay in enumerate(expected_delays, start=1):
        job = await queue.claim(sm, KINDS, "t")
        assert job is not None and job.id == job_id
        status = await queue.fail(sm, job, ValueError(f"bad {attempt}"), backoff_base_s=30)
        assert status is JobStatus.QUEUED
        async with sm() as s:
            row = (
                await s.execute(
                    select(Job, func.extract("epoch", Job.run_after - func.now())).where(
                        Job.id == job_id
                    )
                )
            ).one()
        stored, wait_s = row
        assert stored.attempts == attempt
        assert stored.last_error == f"ValueError: bad {attempt}"
        assert stored.locked_at is None and stored.heartbeat_at is None
        assert delay - 2 < float(wait_s) <= delay
        assert await queue.claim(sm, KINDS, "t") is None  # backoff respected
        await _set(sm, job_id, run_after=func.now())

    job = await queue.claim(sm, KINDS, "t")
    assert job is not None
    assert await queue.fail(sm, job, "x" * 5000) is JobStatus.FAILED
    stored = await get_job(sm, job_id)
    assert stored.status is JobStatus.FAILED and stored.attempts == 3
    assert stored.last_error is not None and len(stored.last_error) == queue.ERROR_MAX_CHARS


async def test_fail_permanent_and_chapter_audio_follows(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm, chapter_status=ChapterAudioStatus.SYNTHESIZING)
    await add_job(
        sm, JobKind.SYNTH_CHAPTER, render_id=refs.render_id, chapter_id=refs.chapter_ids[0]
    )
    job = await queue.claim(sm, [JobKind.SYNTH_CHAPTER], "t")
    assert job is not None
    assert await queue.fail(sm, job, "bad", permanent=True) is JobStatus.FAILED
    assert (await get_job(sm, job.id)).attempts == 1
    assert (
        await chapter_status(sm, refs.render_id, refs.chapter_ids[0])
    ) is ChapterAudioStatus.FAILED


async def test_yield_back_keeps_attempts(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm, chapter_status=ChapterAudioStatus.SYNTHESIZING)
    job_id = await add_job(
        sm, JobKind.SYNTH_CHAPTER, render_id=refs.render_id, chapter_id=refs.chapter_ids[0]
    )
    await _set(sm, job_id, attempts=1)
    job = await queue.claim(sm, [JobKind.SYNTH_CHAPTER], "t")
    assert job is not None
    async with session_scope(sm) as s:
        await queue.yield_back(s, job)
    stored = await get_job(sm, job_id)
    assert (stored.status, stored.attempts, stored.locked_at) == (JobStatus.QUEUED, 1, None)
    assert (
        await chapter_status(sm, refs.render_id, refs.chapter_ids[0])
    ) is ChapterAudioStatus.PENDING
    with pytest.raises(LeaseLost):  # already queued
        async with session_scope(sm) as s:
            await queue.yield_back(s, job)


async def test_heartbeat_and_lease(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    job_id = await add_job(sm)
    job = await queue.claim(sm, KINDS, "t")
    assert job is not None
    await asyncio.sleep(0.01)
    assert await queue.heartbeat(sm, job)
    stored = await get_job(sm, job_id)
    assert stored.heartbeat_at is not None and job.locked_at is not None
    assert stored.heartbeat_at > job.locked_at

    # Requeued (e.g. by the reaper) and claimed again: the old lease is dead.
    async with session_scope(sm) as s:
        await queue.yield_back(s, job)
    again = await queue.claim(sm, KINDS, "t2")
    assert again is not None and again.locked_at != job.locked_at
    assert not await queue.heartbeat(sm, job)
    assert await queue.fail(sm, job, "late") is None
    with pytest.raises(LeaseLost):
        async with session_scope(sm) as s:
            await queue.complete(s, job)
    async with session_scope(sm) as s:
        await queue.complete(s, again)
    assert (await get_job(sm, job_id)).status is JobStatus.DONE


async def test_finish_and_requeue_if_running(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    await add_job(sm)
    job = await queue.claim(sm, KINDS, "t")
    assert job is not None
    assert await queue.requeue_if_running(sm, job)
    assert not await queue.finish_if_running(sm, job)
    job = await queue.claim(sm, KINDS, "t")
    assert job is not None
    assert await queue.finish_if_running(sm, job)
    assert not await queue.requeue_if_running(sm, job)


# ---- scheduling decisions ---------------------------------------------------------------------


async def test_has_higher_priority_than(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm, chapters=2)
    await add_job(
        sm,
        JobKind.SYNTH_CHAPTER,
        priority=priority.background(0),
        render_id=refs.render_id,
        chapter_id=refs.chapter_ids[0],
    )
    job = await queue.claim(sm, [JobKind.SYNTH_CHAPTER], "d")
    assert job is not None
    dispatcher_kinds = [JobKind.SYNTH_CHAPTER, JobKind.VOICE_PREVIEW]

    async def check(kinds: list[JobKind] | None = None) -> bool:
        async with sm() as s:
            return await queue.has_higher_priority_than(s, job, kinds)

    assert not await check()
    await add_job(sm, JobKind.VOICE_PREVIEW, priority=priority.VOICE_PREVIEW)
    assert not await check()  # default: same kind only
    assert await check(dispatcher_kinds)
    await add_job(sm, JobKind.SYNTH_CHAPTER, priority=priority.background(1))
    assert not await check()  # 101 is not more urgent than 100

    lookahead = await add_job(
        sm,
        JobKind.SYNTH_CHAPTER,
        priority=priority.LOOKAHEAD,
        render_id=refs.render_id,
        chapter_id=refs.chapter_ids[1],
    )
    assert await check()
    async with session_scope(sm) as s:  # the running job itself is promoted above it
        await queue.reprioritize(
            s, render_id=refs.render_id, chapter_ids=[refs.chapter_ids[0]], priority=1
        )
    assert not await check()
    await _set(sm, lookahead, priority=0)
    async with session_scope(sm) as s:
        await queue.pause_book(s, refs.book_id, True)
    assert not await check()  # paused renders' jobs are not claimable


async def test_cancel_render(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm, chapters=3, chapter_status=ChapterAudioStatus.SYNTHESIZING)
    other = await make_render(sm)
    ids = [
        await add_job(sm, JobKind.SYNTH_CHAPTER, render_id=refs.render_id, chapter_id=c)
        for c in refs.chapter_ids
    ]
    other_id = await add_job(sm, JobKind.SYNTH_CHAPTER, render_id=other.render_id)
    running = await queue.claim(sm, [JobKind.SYNTH_CHAPTER], "d")
    assert running is not None and running.id == ids[0]

    async with session_scope(sm) as s:
        cancelled = await queue.cancel_render(s, refs.render_id)
    assert sorted(cancelled) == ids[1:]
    assert (await get_job(sm, ids[0])).status is JobStatus.RUNNING
    assert (await get_job(sm, other_id)).status is JobStatus.QUEUED
    async with sm() as s:
        assert await queue.is_cancelled(s, running)
        assert not await queue.is_paused(s, running)
        render = await s.get(Render, refs.render_id)
        assert render is not None and render.cancelled_at is not None

    # A job enqueued later for the cancelled render is never claimed.
    await add_job(sm, JobKind.SYNTH_CHAPTER, priority=0, render_id=refs.render_id)
    assert await _claim_all(sm, [JobKind.SYNTH_CHAPTER]) == [other_id]

    async with session_scope(sm) as s:
        await queue.mark_cancelled(s, running)
    assert (await get_job(sm, ids[0])).status is JobStatus.CANCELLED
    assert (
        await chapter_status(sm, refs.render_id, refs.chapter_ids[0])
    ) is ChapterAudioStatus.PENDING


async def test_cancel_render_releases_chapters_waiting_for_assembly(db_sessionmaker: SM) -> None:
    """Regression (system tests): a queued assemble job cancelled with its render left the
    chapter ``assembling`` with no job, so resuming the render never finished it."""
    sm = db_sessionmaker
    refs = await make_render(sm, chapters=2, chapter_status=ChapterAudioStatus.ASSEMBLING)
    waiting, running_ch = refs.chapter_ids
    queued_id = await add_job(
        sm, JobKind.ASSEMBLE_CHAPTER, render_id=refs.render_id, chapter_id=waiting
    )
    running_id = await add_job(
        sm, JobKind.ASSEMBLE_CHAPTER, priority=0, render_id=refs.render_id, chapter_id=running_ch
    )
    running = await queue.claim(sm, [JobKind.ASSEMBLE_CHAPTER], "w")
    assert running is not None and running.id == running_id

    async with session_scope(sm) as s:
        assert await queue.cancel_render(s, refs.render_id) == [queued_id]
    assert await chapter_status(sm, refs.render_id, waiting) is ChapterAudioStatus.PENDING
    # The running assembly is left alone: it finishes the chapter.
    assert await chapter_status(sm, refs.render_id, running_ch) is ChapterAudioStatus.ASSEMBLING


async def test_pause_and_resume_book(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm)
    job_id = await add_job(sm, render_id=refs.render_id)
    async with session_scope(sm) as s:
        assert await queue.pause_book(s, refs.book_id, True) == 1
        assert await queue.pause_book(s, refs.book_id, True) == 0
    assert await queue.claim(sm, KINDS, "t") is None
    async with session_scope(sm) as s:
        assert await queue.pause_book(s, refs.book_id, False) == 1
    job = await queue.claim(sm, KINDS, "t")
    assert job is not None and job.id == job_id


async def test_reprioritize(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm, chapters=3)
    c0, c1, c2 = refs.chapter_ids
    j0 = await add_job(sm, priority=priority.background(0), render_id=refs.render_id, chapter_id=c0)
    j1 = await add_job(sm, priority=priority.LOOKAHEAD, render_id=refs.render_id, chapter_id=c1)
    j2 = await add_job(sm, priority=priority.stale(2), render_id=refs.render_id, chapter_id=c2)

    async def priorities() -> list[int]:
        return [(await get_job(sm, j)).priority for j in (j0, j1, j2)]

    async with session_scope(sm) as s:
        n = await queue.reprioritize(s, render_id=refs.render_id, priority=priority.PRIORITIZE_BOOK)
    assert n == 3 and await priorities() == [2, 2, 2]
    async with session_scope(sm) as s:  # never demotes unless asked
        n = await queue.reprioritize(s, render_id=refs.render_id, priority=priority.background(0))
    assert n == 0
    async with session_scope(sm) as s:
        n = await queue.reprioritize(
            s,
            render_id=refs.render_id,
            chapter_ids=[c2],
            priority=priority.stale(2),
            allow_demote=True,
        )
    assert n == 1 and await priorities() == [2, 2, 502]


async def test_retry_failed(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm)
    other = await make_render(sm)
    render_job = await add_job(sm, render_id=refs.render_id)
    parse_job = await add_job(sm, JobKind.PARSE_BOOK, payload={"book_id": str(refs.book_id)})
    other_job = await add_job(sm, render_id=other.render_id)
    for job_id in (render_job, parse_job, other_job):
        await _set(sm, job_id, status=JobStatus.FAILED, attempts=3, last_error="x")

    async with session_scope(sm) as s:
        assert sorted(await queue.retry_failed(s, book_id=refs.book_id)) == [render_job, parse_job]
    for job_id in (render_job, parse_job):
        stored = await get_job(sm, job_id)
        assert (stored.status, stored.attempts) == (JobStatus.QUEUED, 0)
    assert (await get_job(sm, other_job)).status is JobStatus.FAILED
    async with session_scope(sm) as s:
        assert await queue.retry_failed(s, render_id=other.render_id) == [other_job]
        with pytest.raises(ValueError):
            await queue.retry_failed(s)


async def test_enqueue_unique(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm)

    async def enqueue_unique() -> Job | None:
        async with session_scope(sm) as s:
            job = await queue.enqueue_unique(
                s,
                JobKind.ASSEMBLE_CHAPTER,
                {},
                priority=1,
                render_id=refs.render_id,
                chapter_id=refs.chapter_ids[0],
            )
            await asyncio.sleep(0.05)  # widen the race window
            return job

    results = await asyncio.gather(*(enqueue_unique() for _ in range(5)))
    created = [job for job in results if job is not None]
    assert len(created) == 1
    job = await queue.claim(sm, [JobKind.ASSEMBLE_CHAPTER], "t")
    assert job is not None
    assert await enqueue_unique() is None  # running counts too
    async with session_scope(sm) as s:
        await queue.complete(s, job)
    assert await enqueue_unique() is not None  # done does not


async def test_bulk_transition_rejects_illegal_edges(db_sessionmaker: SM) -> None:
    async with session_scope(db_sessionmaker) as s:
        with pytest.raises(ValueError):
            await queue.bulk_transition(s, Job.id > 0, JobStatus.DONE, [JobStatus.QUEUED])
