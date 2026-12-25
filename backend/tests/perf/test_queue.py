"""Job queue: claim latency/throughput, plans, preemption check, reaper and gauges (T4 §2).

Queues of 1k and 10k ``synth_chapter`` jobs spread over renders of 25 chapters, on top of the
history a library accumulates (3 done jobs per rendered chapter + one ``parse_book`` per book).
Workers are asyncio slots of one process, like ``python -m app.jobs.worker --concurrency N``:
each loops claim -> complete (an empty handler), so this measures pure queue overhead.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.jobs import queue
from app.jobs.metrics import refresh_queue_gauges
from app.jobs.reaper import reap_stale_jobs
from app.jobs.worker import ROLE_KINDS, Role
from app.models import Job, JobStatus, Render
from tests.perf.library import seed_library
from tests.perf.sqlplan import capture_sql, explain, find
from tests.perf.stats import summary_ms

pytestmark = [pytest.mark.perf, pytest.mark.integration]

SM = async_sessionmaker[AsyncSession]
DISPATCHER = ROLE_KINDS[Role.DISPATCHER]
WORKER = ROLE_KINDS[Role.WORKER]


async def _drain(sm: SM, workers: int, limit: int) -> tuple[list[float], float, int]:
    """``workers`` slots claim and complete jobs until ``limit`` jobs are done."""
    latencies: list[float] = []
    done = 0
    lock = asyncio.Lock()

    async def slot(i: int) -> None:
        nonlocal done
        while True:
            async with lock:
                if done >= limit:
                    return
                done += 1
            t = time.perf_counter()
            job = await queue.claim(sm, DISPATCHER, f"perf/{i}")
            latencies.append(time.perf_counter() - t)
            assert job is not None
            async with session_scope(sm) as s:
                await queue.complete(s, job)

    started = time.perf_counter()
    await asyncio.gather(*(slot(i) for i in range(workers)))
    return latencies, time.perf_counter() - started, done


async def _timed_calls(n: int, call: Callable[[], Any]) -> list[float]:
    out = []
    for _ in range(n):
        t = time.perf_counter()
        await call()
        out.append(time.perf_counter() - t)
    return out


@pytest.mark.parametrize("queued", [1_000, 10_000])
async def test_queue(
    queued: int,
    perf_engine: AsyncEngine,
    perf_sm: SM,
    record: Callable[[str, dict[str, Any]], None],
) -> None:
    sm = perf_sm
    await seed_library(perf_engine, books=queued // 25, chapters=25, segments=0, progress=False)
    async with sm() as s:
        total_jobs = await s.scalar(select(func.count()).select_from(Job))
        n_queued = await s.scalar(
            select(func.count()).select_from(Job).where(Job.status == JobStatus.QUEUED)
        )
    assert n_queued == queued
    out: dict[str, Any] = {"jobs_in_table": total_jobs, "queued": n_queued}

    # -- plans with the full queue ------------------------------------------------------------
    with capture_sql(perf_engine) as captured:
        job = await queue.claim(sm, DISPATCHER, "plan")
        assert job is not None
        async with sm() as s:
            await queue.has_higher_priority_than(s, job, DISPATCHER)
        await queue.claim(sm, WORKER, "plan")  # nothing claimable for the worker role
    claim_q = find(captured, r"FROM jobs.*FOR UPDATE SKIP LOCKED")
    hp_q = find(captured, r"jobs_1\.priority|anon_1|SELECT jobs\.id\s+FROM jobs.*jobs\.id !=")
    worker_claim_q = [q for q in captured if "FOR UPDATE SKIP LOCKED" in q.statement][-1]
    async with sm() as s:
        claim_plan = await explain(s, claim_q)
        hp_plan = await explain(s, hp_q)
        idle_plan = await explain(s, worker_claim_q)
    out["claim_plan_uses_partial_index"] = claim_plan.uses("ix_jobs_queued_priority_created_at")
    out["claim_explain_ms"] = claim_plan.execution_ms
    out["has_higher_priority_explain_ms"] = hp_plan.execution_ms
    out["worker_role_idle_claim_explain_ms"] = idle_plan.execution_ms
    out["plans"] = {
        "claim": claim_plan.text,
        "has_higher_priority_than": hp_plan.text,
        "worker_role_idle_claim": idle_plan.text,
    }

    # -- single-call latencies ----------------------------------------------------------------
    async def hp() -> None:
        async with sm() as s:
            await queue.has_higher_priority_than(s, job, DISPATCHER)

    out["has_higher_priority_than"] = summary_ms(await _timed_calls(200, hp))
    out["worker_role_idle_claim"] = summary_ms(
        await _timed_calls(100, lambda: queue.claim(sm, WORKER, "idle"))
    )
    async with session_scope(sm) as s:
        await queue.complete(s, job)

    # -- paused books ahead of the queue: the claim has to skip their rows --------------------
    async with session_scope(sm) as s:
        first_half = select(Render.id).where(Render.is_default).order_by(Render.created_at)
        ids = (await s.scalars(first_half.limit(queued // 25 // 2))).all()
        await s.execute(update(Render).where(Render.id.in_(ids)).values(paused=True))
    paused_lat = []
    for _ in range(50):
        t = time.perf_counter()
        claimed = await queue.claim(sm, DISPATCHER, "paused")
        paused_lat.append(time.perf_counter() - t)
        assert claimed is not None
        async with session_scope(sm) as s:
            await queue.complete(s, claimed)
    out["claim_half_queue_paused"] = summary_ms(paused_lat)
    with capture_sql(perf_engine) as captured:
        await queue.claim(sm, DISPATCHER, "plan")
    async with sm() as s:
        out["plans"]["claim_half_queue_paused"] = (
            await explain(s, [q for q in captured if "SKIP LOCKED" in q.statement][0])
        ).text
    async with session_scope(sm) as s:
        await s.execute(update(Render).values(paused=False))
        await s.execute(
            update(Job).where(Job.status == JobStatus.RUNNING).values(status=JobStatus.DONE)
        )

    # -- reaper, gauges (8 running jobs with a stale heartbeat) -------------------------------
    async with session_scope(sm) as s:
        await s.execute(
            text(
                "UPDATE jobs SET status = 'running', locked_at = now() - interval '10 min', "
                "heartbeat_at = now() - interval '10 min' WHERE id IN ("
                "SELECT id FROM jobs WHERE status = 'queued' ORDER BY priority LIMIT 8)"
            )
        )
    with capture_sql(perf_engine) as captured:
        async with session_scope(sm) as s:
            t = time.perf_counter()
            reaped = await reap_stale_jobs(s, stale_after_s=120)
            out["reaper_8_stale_ms"] = round((time.perf_counter() - t) * 1000, 2)
    assert len(reaped) == 8
    reap_q = find(captured, r"UPDATE jobs SET status")
    async with sm() as s:
        out["plans"]["reaper"] = (await explain(s, reap_q)).text

    async def reap_noop() -> None:
        async with session_scope(sm) as s:
            await reap_stale_jobs(s, stale_after_s=120)

    async def gauges() -> None:
        async with sm() as s:
            await refresh_queue_gauges(s)

    out["reaper_nothing_stale"] = summary_ms(await _timed_calls(50, reap_noop))
    out["queue_gauges"] = summary_ms(await _timed_calls(20, gauges))

    # -- throughput: drain with 4 then 8 slots ------------------------------------------------
    per_run = min(queued // 2 - 100, 2_000)
    for workers in (4, 8):
        lat, wall, n = await _drain(sm, workers, per_run)
        out[f"drain_{workers}_workers"] = {
            "jobs": n,
            "jobs_per_s": round(n / wall, 1),
            "claim": summary_ms(lat),
        }
    record(f"queue.{queued}", out)

    assert out["claim_explain_ms"] < 50
    assert out["drain_8_workers"]["jobs_per_s"] > 20
