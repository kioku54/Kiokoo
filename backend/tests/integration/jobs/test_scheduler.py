"""Reaper, maintenance tasks, advisory-locked scheduler and queue gauges."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.core.storage import Storage
from app.jobs import queue, reaper, scheduler
from app.jobs.metrics import refresh_queue_gauges
from app.jobs.scheduler import PeriodicTask, TaskDeps
from app.models import (
    Book,
    BookFormat,
    BookStatus,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
)

from .helpers import add_job, chapter_status, get_job, make_render

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]


async def test_reaper_requeues_stale_running_jobs(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm, chapters=2, chapter_status=ChapterAudioStatus.SYNTHESIZING)
    stale_id = await add_job(
        sm, JobKind.SYNTH_CHAPTER, render_id=refs.render_id, chapter_id=refs.chapter_ids[0]
    )
    fresh_id = await add_job(
        sm, JobKind.SYNTH_CHAPTER, render_id=refs.render_id, chapter_id=refs.chapter_ids[1]
    )
    async with session_scope(sm) as s:
        await s.execute(update(Job).values(attempts=1))
    stale = await queue.claim(sm, [JobKind.SYNTH_CHAPTER], "dead")
    fresh = await queue.claim(sm, [JobKind.SYNTH_CHAPTER], "alive")
    assert stale is not None and fresh is not None and stale.id == stale_id
    async with session_scope(sm) as s:
        await s.execute(
            update(Job)
            .where(Job.id == stale_id)
            .values(heartbeat_at=func.now() - timedelta(minutes=3))
        )

    async with session_scope(sm) as s:
        assert await reaper.reap_stale_jobs(s, stale_after_s=120) == [stale_id]

    reaped = await get_job(sm, stale_id)
    assert (reaped.status, reaped.attempts, reaped.locked_at) == (JobStatus.QUEUED, 1, None)
    assert (await get_job(sm, fresh_id)).status is JobStatus.RUNNING
    assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) is (
        ChapterAudioStatus.PENDING
    )
    assert await chapter_status(sm, refs.render_id, refs.chapter_ids[1]) is (
        ChapterAudioStatus.SYNTHESIZING
    )
    # The dead worker's late heartbeat tells it the lease is gone.
    assert not await queue.heartbeat(sm, stale)


async def test_advisory_lock_prevents_double_runs(db_sessionmaker: SM) -> None:
    calls = 0

    async def slow(session: AsyncSession, deps: TaskDeps) -> None:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.3)

    task = PeriodicTask("test_slow", interval_s=3600, func=slow, lock_id=0x7E57)
    deps = TaskDeps(storage=None, settings=Settings())  # type: ignore[arg-type]
    results = await asyncio.gather(
        *(scheduler.run_once(db_sessionmaker, task, deps) for _ in range(4))
    )
    assert sorted(results) == [False, False, False, True]
    assert calls == 1
    # Not due again within the interval, from any process.
    assert not await scheduler.run_once(db_sessionmaker, task, deps)
    fast = PeriodicTask("test_slow", interval_s=0, func=slow, lock_id=0x7E57)
    assert await scheduler.run_once(db_sessionmaker, fast, deps)
    assert calls == 2


async def test_run_periodic_stops_and_survives_errors(db_sessionmaker: SM) -> None:
    calls = 0

    async def flaky(session: AsyncSession, deps: TaskDeps) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("boom")

    stop = asyncio.Event()
    deps = TaskDeps(storage=None, settings=Settings())  # type: ignore[arg-type]
    runner = asyncio.create_task(
        scheduler.run_periodic(db_sessionmaker, [PeriodicTask("flaky", 0.05, flaky)], deps, stop)
    )
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.wait_for(runner, 2)
    assert calls >= 3


async def test_cleanup_abandoned_uploads(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker

    async def book(status: BookStatus, age: timedelta) -> uuid.UUID:
        async with session_scope(sm) as s:
            row = Book(
                status=status,
                source_key="k",
                source_sha=uuid.uuid4().hex,
                format=BookFormat.EPUB,
                title="t",
            )
            s.add(row)
            await s.flush()
            await s.execute(
                update(Book).where(Book.id == row.id).values(created_at=func.now() - age)
            )
            return row.id

    old = await book(BookStatus.UPLOADING, timedelta(hours=25))
    young = await book(BookStatus.UPLOADING, timedelta(hours=1))
    ready = await book(BookStatus.READY, timedelta(days=9))

    async with session_scope(sm) as s:
        assert await reaper.cleanup_abandoned_uploads(s, older_than_s=24 * 3600) == [old]
    async with sm() as s:
        remaining = set((await s.execute(select(Book.id))).scalars())
        job = (await s.execute(select(Job))).scalar_one()
    assert remaining == {young, ready}
    assert job.kind is JobKind.DELETE_OBJECTS and job.payload == {"prefixes": [f"books/{old}/"]}


async def test_sweep_orphan_objects(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm)
    prefix = f"audio/sweep-{uuid.uuid4().hex[:8]}/"
    kept, timings, orphan = (f"{prefix}{name}" for name in ("a.m4a", "a.json", "b.m4a"))
    for key in (kept, timings, orphan):
        minio_storage.put_bytes(key, b"x")
    async with session_scope(sm) as s:
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.render_id == refs.render_id)
            .values(audio_key=kept, timings_key=timings)
        )

    async def sweep(**kwargs: object) -> list[str]:
        async with session_scope(sm) as s:
            return await reaper.sweep_orphan_objects(s, minio_storage, prefix=prefix, **kwargs)  # type: ignore[arg-type]

    assert await sweep(min_age_s=3600, dry_run=False) == []  # too young to touch
    assert await sweep(min_age_s=0) == [orphan]  # dry run by default
    assert minio_storage.exists(orphan)
    assert await sweep(min_age_s=0, dry_run=False) == [orphan]
    assert not minio_storage.exists(orphan)
    assert minio_storage.exists(kept) and minio_storage.exists(timings)


async def test_queue_gauges(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    await add_job(sm, JobKind.PARSE_BOOK)
    await add_job(sm, JobKind.PARSE_BOOK)
    await add_job(sm, JobKind.SEND_PUSH)
    async with session_scope(sm) as s:
        await s.execute(update(Job).values(created_at=func.now() - timedelta(seconds=90)))
        await refresh_queue_gauges(s)

    def sample(name: str, **labels: str) -> float | None:
        return REGISTRY.get_sample_value(name, labels)

    assert sample("kioku_jobs_queued", kind="parse_book") == 2
    assert sample("kioku_jobs_queued", kind="send_push") == 1
    assert sample("kioku_jobs_queued", kind="synth_chapter") == 0
    age = sample("kioku_oldest_queued_age_seconds")
    assert age is not None and 89 <= age < 120


def test_default_tasks_have_distinct_locks() -> None:
    tasks = scheduler.default_tasks(Settings())
    locks = [t.lock_id for t in tasks if t.lock_id is not None]
    assert len(locks) == len(set(locks)) == 4
    assert {t.name for t in tasks} == {
        "reaper",
        "upload_cleanup",
        "orphan_sweep",
        "login_prune",
        "queue_metrics",
    }
