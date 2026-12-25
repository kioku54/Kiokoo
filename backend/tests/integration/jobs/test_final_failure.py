"""``register(kind, on_final_failure=...)``: the hook runs once, only when a job ends ``failed``."""

import asyncio
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.jobs.handlers.parse_book import mark_book_failed
from app.jobs.queue import PermanentJobError
from app.jobs.registry import FINAL_FAILURE_HOOKS, FinalFailureHook, JobContext, load_handlers
from app.jobs.worker import Worker
from app.models import Job, JobKind, JobStatus

from .helpers import add_job, get_job, wait_until

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]
KIND = JobKind.SEND_PUSH


def test_parse_book_registers_its_hook() -> None:
    load_handlers()
    assert FINAL_FAILURE_HOOKS[JobKind.PARSE_BOOK] is mark_book_failed


async def _run(sm: SM, hook: FinalFailureHook, job_ids: list[int]) -> None:
    async def handler(ctx: JobContext) -> None:
        if ctx.job.payload.get("ok"):
            return
        if ctx.job.payload.get("permanent"):
            raise PermanentJobError("bad input")
        raise RuntimeError("flaky")

    settings: dict[str, Any] = {
        "worker_idle_poll_min_s": 0.02,
        "worker_idle_poll_max_s": 0.1,
        "job_backoff_base_s": 0.0,
        "job_max_attempts": 3,
    }
    worker = Worker(
        kinds=(KIND,),
        sessionmaker=sm,
        storage=None,  # type: ignore[arg-type]
        settings=Settings(**settings),
        handlers={KIND: handler},
        on_final_failure={KIND: hook},
    )
    task = asyncio.create_task(worker.run())

    async def all_finished() -> bool:
        statuses = [(await get_job(sm, j)).status for j in job_ids]
        return all(s in (JobStatus.DONE, JobStatus.FAILED) for s in statuses)

    try:
        await wait_until(all_finished, within_s=10)
        await asyncio.sleep(0.1)  # the hook runs right after the failed status commits
    finally:
        worker.stop()
        await asyncio.wait_for(task, 5)


async def test_hook_runs_on_permanent_failure_and_after_last_attempt(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    calls: list[tuple[int, JobStatus, int, str]] = []

    async def hook(job: Job, sessionmaker: SM, error: BaseException) -> None:
        assert sessionmaker is sm
        stored = await get_job(sessionmaker, job.id)  # failure already committed
        calls.append((job.id, stored.status, stored.attempts, str(error)))

    ok = await add_job(sm, KIND, payload={"ok": True})
    permanent = await add_job(sm, KIND, payload={"permanent": True})
    flaky = await add_job(sm, KIND, payload={})
    await _run(sm, hook, [ok, permanent, flaky])

    assert sorted(calls) == [
        (permanent, JobStatus.FAILED, 1, "bad input"),
        (flaky, JobStatus.FAILED, 3, "flaky"),
    ]


async def test_hook_errors_are_contained(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker

    async def hook(job: Job, sessionmaker: SM, error: BaseException) -> None:
        raise RuntimeError("hook broke")

    first = await add_job(sm, KIND, payload={"permanent": True})
    second = await add_job(sm, KIND, payload={"ok": True})
    await _run(sm, hook, [first, second])  # the worker keeps going
    assert (await get_job(sm, first)).status is JobStatus.FAILED
    assert (await get_job(sm, second)).status is JobStatus.DONE
