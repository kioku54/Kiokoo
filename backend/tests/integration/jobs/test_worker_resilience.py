"""Worker runtime under infrastructure failures: a broken claim, bookkeeping, failure
recording, final-failure hook, heartbeat or interrupted-job requeue must never kill a slot;
the job is left for retry or for the reaper. Also periodic tasks and lease fencing."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import session_scope
from app.jobs import queue
from app.jobs.registry import JobContext
from app.jobs.scheduler import PeriodicTask, TaskDeps
from app.jobs.worker import Worker
from app.models import Job, JobKind, JobStatus

from .helpers import add_job, get_job, wait_until
from .test_worker import SM, running_worker

pytestmark = pytest.mark.integration

KIND = JobKind.SEND_PUSH


async def _status_is(sm: SM, job_id: int, status: JobStatus) -> bool:
    return (await get_job(sm, job_id)).status is status


def test_concurrency_must_be_positive() -> None:
    with pytest.raises(ValueError, match="concurrency"):
        Worker(
            kinds=(KIND,),
            sessionmaker=None,  # type: ignore[arg-type]
            storage=None,  # type: ignore[arg-type]
            settings=Settings(),
            concurrency=0,
        )


async def test_claim_errors_are_survived(db_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch):
    sm = db_sessionmaker
    real_claim = queue.claim
    failures = 0

    async def flaky_claim(*args: Any, **kwargs: Any) -> Job | None:
        nonlocal failures
        if failures < 3:
            failures += 1
            raise ConnectionError("database restarting")
        return await real_claim(*args, **kwargs)

    monkeypatch.setattr(queue, "claim", flaky_claim)
    ran = asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        ran.set()

    async with running_worker(sm, {KIND: handler}):
        job_id = await add_job(sm, KIND)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.DONE))
    assert failures == 3 and ran.is_set()


async def test_bookkeeping_error_leaves_job_running_for_the_reaper(
    db_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = db_sessionmaker
    real_finish = queue.finish_if_running
    broken_once = False

    async def finish(sessionmaker: Any, job: Job) -> bool:
        nonlocal broken_once
        if not broken_once:
            broken_once = True
            raise ConnectionError("lost connection while committing")
        return await real_finish(sessionmaker, job)

    monkeypatch.setattr(queue, "finish_if_running", finish)

    async def handler(ctx: JobContext) -> None:
        pass

    async with running_worker(sm, {KIND: handler}):
        first = await add_job(sm, KIND)
        await wait_until(lambda: asyncio.sleep(0, broken_once))
        second = await add_job(sm, KIND)
        # The slot survived: the next job is processed normally.
        await wait_until(lambda: _status_is(sm, second, JobStatus.DONE))
    job = await get_job(sm, first)
    assert job.status is JobStatus.RUNNING  # the reaper requeues it once its heartbeat is stale


async def test_unrecorded_failure_skips_the_hook(
    db_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = db_sessionmaker
    hook_calls: list[int] = []

    async def broken_fail(*args: Any, **kwargs: Any) -> JobStatus:
        raise ConnectionError("cannot record the failure")

    async def hook(job: Job, sessionmaker: Any, exc: BaseException) -> None:
        hook_calls.append(job.id)

    async def handler(ctx: JobContext) -> None:
        raise queue.PermanentJobError("bad payload")

    monkeypatch.setattr(queue, "fail", broken_fail)
    worker_done = asyncio.Event()

    async def marker(ctx: JobContext) -> None:
        worker_done.set()

    async with running_worker(
        sm, {KIND: handler, JobKind.DELETE_OBJECTS: marker}, kinds=(KIND, JobKind.DELETE_OBJECTS)
    ) as worker:
        worker.on_final_failure = {KIND: hook}
        job_id = await add_job(sm, KIND, priority=1)
        await add_job(sm, JobKind.DELETE_OBJECTS, priority=2)
        await asyncio.wait_for(worker_done.wait(), 5)
    assert hook_calls == []
    assert (await get_job(sm, job_id)).status is JobStatus.RUNNING  # left for the reaper


async def test_lease_lost_mid_run_is_not_marked_done(db_sessionmaker: SM) -> None:
    """Fencing: the reaper took the job back while the handler was still running; the
    stale worker's completion must not overwrite the new lease."""
    sm = db_sessionmaker
    started, release = asyncio.Event(), asyncio.Event()
    observed: list[bool] = []

    async def handler(ctx: JobContext) -> None:
        started.set()
        await release.wait()
        observed.append(await ctx.heartbeat())

    async with running_worker(sm, {KIND: handler}, job_heartbeat_interval_s=3600):
        job_id = await add_job(sm, KIND)
        await asyncio.wait_for(started.wait(), 3)
        async with session_scope(sm) as s:  # requeued by the reaper and claimed again
            await s.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(locked_at=Job.locked_at + timedelta(seconds=1))
            )
        release.set()
        await wait_until(lambda: asyncio.sleep(0, bool(observed)))
        await asyncio.sleep(0.1)
    job = await get_job(sm, job_id)
    assert observed == [False]
    assert job.status is JobStatus.RUNNING  # still owned by the new lease, not done


async def test_heartbeat_errors_do_not_stop_the_job(
    db_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = db_sessionmaker
    beats = 0

    async def broken_heartbeat(sessionmaker: Any, job: Job) -> bool:
        nonlocal beats
        beats += 1
        raise ConnectionError("heartbeat failed")

    monkeypatch.setattr(queue, "heartbeat", broken_heartbeat)

    async def handler(ctx: JobContext) -> None:
        await asyncio.sleep(0.25)

    async with running_worker(sm, {KIND: handler}):
        job_id = await add_job(sm, KIND)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.DONE))
    assert beats >= 2  # kept trying after the first error


async def test_interrupted_job_requeue_failure_is_left_for_the_reaper(
    db_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = db_sessionmaker
    started = asyncio.Event()

    async def broken_requeue(*args: Any, **kwargs: Any) -> bool:
        raise ConnectionError("database gone during shutdown")

    monkeypatch.setattr(queue, "requeue_if_running", broken_requeue)

    async def handler(ctx: JobContext) -> None:
        started.set()
        await asyncio.sleep(3600)

    async with running_worker(sm, {KIND: handler}, worker_shutdown_grace_s=0.1):
        job_id = await add_job(sm, KIND)
        await asyncio.wait_for(started.wait(), 3)
    # Shutdown still completed (running_worker waits for it); the job stays running.
    assert (await get_job(sm, job_id)).status is JobStatus.RUNNING


async def test_worker_runs_its_periodic_tasks(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    calls = 0

    async def tick(session: AsyncSession, deps: TaskDeps) -> None:
        nonlocal calls
        assert isinstance(deps.settings, Settings)
        calls += 1

    worker = Worker(
        kinds=(KIND,),
        sessionmaker=sm,
        storage=None,  # type: ignore[arg-type]
        settings=Settings(worker_idle_poll_min_s=0.02, worker_idle_poll_max_s=0.05),
        handlers={},
        periodic_tasks=[PeriodicTask("tick", 0.05, tick)],
    )
    task = asyncio.create_task(worker.run())
    await wait_until(lambda: asyncio.sleep(0, calls >= 3))
    worker.stop()
    worker.stop()  # idempotent
    await asyncio.wait_for(task, 5)
