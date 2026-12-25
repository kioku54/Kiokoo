"""Worker runtime end to end: claim -> handler -> done/fail, wakeups, heartbeats, shutdown."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.core.storage import Storage
from app.jobs import queue
from app.jobs.registry import Handler, JobContext, StopReason, load_handlers
from app.jobs.worker import ROLE_KINDS, Role, Worker, _parse_args
from app.models import Job, JobKind, JobStatus

from .helpers import add_job, get_job, make_render, wait_until

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]
KIND = JobKind.SEND_PUSH


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "worker_idle_poll_min_s": 0.02,
        "worker_idle_poll_max_s": 0.1,
        "job_heartbeat_interval_s": 0.05,
        "job_backoff_base_s": 0.0,
        "worker_shutdown_grace_s": 0.3,
    }
    return Settings(**(base | overrides))


@contextlib.asynccontextmanager
async def running_worker(
    sm: SM,
    handlers: Mapping[JobKind, Handler],
    *,
    kinds: tuple[JobKind, ...] = (KIND,),
    storage: Storage | None = None,
    listen: str | None = None,
    concurrency: int = 1,
    **settings: Any,
) -> AsyncIterator[Worker]:
    worker = Worker(
        kinds=kinds,
        sessionmaker=sm,
        storage=storage,  # type: ignore[arg-type]
        settings=_settings(**settings),
        concurrency=concurrency,
        handlers=handlers,
        listen=listen,
    )
    task = asyncio.create_task(worker.run())
    try:
        yield worker
    finally:
        worker.stop()
        await asyncio.wait_for(task, 5)


async def _status_is(sm: SM, job_id: int, status: JobStatus) -> bool:
    return (await get_job(sm, job_id)).status is status


def test_roles_cover_every_kind_once() -> None:
    kinds = [k for role in Role for k in ROLE_KINDS[role]]
    assert sorted(kinds) == sorted(JobKind)
    assert _parse_args(["--role", "dispatcher", "--concurrency", "2"]).role is Role.DISPATCHER


async def test_runs_jobs_and_marks_them_done(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    seen: list[dict[str, Any]] = []

    async def handler(ctx: JobContext) -> None:
        seen.append(ctx.job.payload)

    async with running_worker(sm, {KIND: handler}, concurrency=2):
        ids = [await add_job(sm, KIND, payload={"n": n}) for n in range(5)]
        for job_id in ids:
            await wait_until(lambda job_id=job_id: _status_is(sm, job_id, JobStatus.DONE))
    assert sorted(p["n"] for p in seen) == list(range(5))


async def test_handler_can_complete_with_next_jobs(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker

    async def handler(ctx: JobContext) -> None:
        async with session_scope(ctx.sessionmaker) as s:
            await queue.complete(
                s, ctx.job, next_jobs=[queue.NextJob(JobKind.DELETE_OBJECTS, {}, priority=1)]
            )

    async with running_worker(sm, {KIND: handler}):
        job_id = await add_job(sm, KIND)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.DONE))
    async with sm() as s:
        kinds = list((await s.execute(select(Job.kind).order_by(Job.id))).scalars())
    assert kinds == [KIND, JobKind.DELETE_OBJECTS]


async def test_notify_wakes_an_idle_worker(db_sessionmaker: SM, migrated_db_url: str) -> None:
    sm = db_sessionmaker
    done = asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        done.set()

    # Polling alone would take 30 s: only the NOTIFY can wake the worker in time.
    async with running_worker(
        sm,
        {KIND: handler},
        listen=migrated_db_url,
        worker_idle_poll_min_s=30,
        worker_idle_poll_max_s=30,
    ):
        await asyncio.sleep(0.5)  # idle, listening
        await add_job(sm, KIND)
        await asyncio.wait_for(done.wait(), 3)


async def test_handler_errors_retry_then_fail(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    calls = 0

    async def handler(ctx: JobContext) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError(f"boom {calls}")

    async with running_worker(sm, {KIND: handler}):
        job_id = await add_job(sm, KIND)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.FAILED))
    job = await get_job(sm, job_id)
    assert calls == 3 and job.attempts == 3
    assert job.last_error == "RuntimeError: boom 3"


async def test_missing_handler_fails_permanently(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    async with running_worker(sm, {}):
        job_id = await add_job(sm, KIND)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.FAILED))
    job = await get_job(sm, job_id)
    assert job.attempts == 1
    assert job.last_error is not None and "no handler registered" in job.last_error


async def test_heartbeats_while_running(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    observed: list[bool] = []

    async def handler(ctx: JobContext) -> None:
        await asyncio.sleep(0.3)
        stored = await get_job(sm, ctx.job.id)
        assert stored.heartbeat_at is not None and ctx.job.locked_at is not None
        observed.append(stored.heartbeat_at > ctx.job.locked_at)

    async with running_worker(sm, {KIND: handler}):
        job_id = await add_job(sm, KIND)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.DONE))
    assert observed == [True]


async def test_shutdown_cooperative_handler_yields(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    started = asyncio.Event()
    reasons: list[StopReason | None] = []

    async def handler(ctx: JobContext) -> None:
        started.set()
        while not ctx.stopping:  # noqa: ASYNC110  (one "batch" per iteration)
            await asyncio.sleep(0.01)
        reasons.append(await ctx.stop_reason())
        async with session_scope(ctx.sessionmaker) as s:
            await queue.yield_back(s, ctx.job)

    async with running_worker(sm, {KIND: handler}):
        job_id = await add_job(sm, KIND)
        await asyncio.wait_for(started.wait(), 3)
    job = await get_job(sm, job_id)
    assert (job.status, job.attempts) == (JobStatus.QUEUED, 0)
    assert reasons == [StopReason.SHUTDOWN]


async def test_shutdown_grace_timeout_requeues_stuck_job(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    started = asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        started.set()
        await asyncio.sleep(3600)  # ignores the shutdown request

    async with running_worker(sm, {KIND: handler}, worker_shutdown_grace_s=0.1):
        job_id = await add_job(sm, KIND)
        await asyncio.wait_for(started.wait(), 3)
    job = await get_job(sm, job_id)
    assert (job.status, job.attempts, job.locked_at) == (JobStatus.QUEUED, 0, None)


async def test_should_stop_sees_pause_and_cancel(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_render(sm)
    reasons: list[StopReason | None] = []
    step = asyncio.Event()

    async def handler(ctx: JobContext) -> None:
        reasons.append(await ctx.stop_reason())
        step.set()
        while not await ctx.should_stop():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        reason = await ctx.stop_reason()
        reasons.append(reason)
        async with session_scope(ctx.sessionmaker) as s:
            if reason is StopReason.CANCELLED:
                await queue.mark_cancelled(s, ctx.job)
            else:
                await queue.yield_back(s, ctx.job)

    async with running_worker(sm, {KIND: handler}):
        job_id = await add_job(sm, KIND, render_id=refs.render_id)
        await asyncio.wait_for(step.wait(), 3)
        async with session_scope(sm) as s:
            await queue.pause_book(s, refs.book_id, True)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.QUEUED))

        step.clear()
        async with session_scope(sm) as s:
            await queue.pause_book(s, refs.book_id, False)
        await asyncio.wait_for(step.wait(), 3)
        async with session_scope(sm) as s:
            await queue.cancel_render(s, refs.render_id)
        await wait_until(lambda: _status_is(sm, job_id, JobStatus.CANCELLED))
    assert reasons == [None, StopReason.PAUSED, None, StopReason.CANCELLED]


async def test_delete_objects_handler(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    handlers = load_handlers()
    assert JobKind.DELETE_OBJECTS in handlers
    keys = ["books/b1/source.epub", "books/b1/cover.jpg", "books/b10/source.epub", "x/y"]
    for key in keys:
        minio_storage.put_bytes(key, b"x")

    async with running_worker(sm, handlers, kinds=(JobKind.DELETE_OBJECTS,), storage=minio_storage):
        ok = await add_job(sm, JobKind.DELETE_OBJECTS, payload={"prefixes": ["books/b1/", "x/"]})
        bad = await add_job(sm, JobKind.DELETE_OBJECTS, payload={"prefixes": ["books/b1"]})
        await wait_until(lambda: _status_is(sm, ok, JobStatus.DONE))
        await wait_until(lambda: _status_is(sm, bad, JobStatus.FAILED))
        again = await add_job(sm, JobKind.DELETE_OBJECTS, payload={"prefixes": ["books/b1/"]})
        await wait_until(lambda: _status_is(sm, again, JobStatus.DONE))  # idempotent
        minio_storage.put_bytes("books/b2/cover-1.jpg", b"x")
        minio_storage.put_bytes("books/b2/cover-2.jpg", b"x")
        single = await add_job(
            sm, JobKind.DELETE_OBJECTS, payload={"keys": ["books/b2/cover-1.jpg", "books/b2/gone"]}
        )
        await wait_until(lambda: _status_is(sm, single, JobStatus.DONE))
        bad_key = await add_job(sm, JobKind.DELETE_OBJECTS, payload={"keys": ["books/b2/"]})
        await wait_until(lambda: _status_is(sm, bad_key, JobStatus.FAILED))

    assert [minio_storage.exists(k) for k in keys] == [False, False, True, False]
    assert not minio_storage.exists("books/b2/cover-1.jpg")
    assert minio_storage.exists("books/b2/cover-2.jpg")
    assert (await get_job(sm, bad)).attempts == 1  # invalid payload: no retries
