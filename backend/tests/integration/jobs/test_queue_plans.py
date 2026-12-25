"""Query plans of the queue's hot paths stay index-only as the jobs table grows (T4).

``has_higher_priority_than`` runs after every dispatcher batch. Without an ORDER BY matching
``ix_jobs_queued_priority_created_at`` the planner could not bound the subquery priority and
fell back to a sequential scan of the whole ``jobs`` table (history included): 4.7 ms with
40k rows vs 0.02 ms through the index (docs/perf-report.md).
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.jobs import queue
from app.jobs.worker import ROLE_KINDS, Role
from app.models import JobKind
from tests.perf.library import seed_library
from tests.perf.sqlplan import capture_sql, explain, find

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]
KINDS = ROLE_KINDS[Role.DISPATCHER]


async def test_has_higher_priority_than_uses_the_queue_index(
    db_engine: AsyncEngine, db_sessionmaker: SM
) -> None:
    sm = db_sessionmaker
    # 400 books x 25 chapters: 10k queued synth jobs on top of 30k done jobs of history.
    await seed_library(db_engine, books=400, chapters=25, segments=0, progress=False)
    job = await queue.claim(sm, KINDS, "plan-test")
    assert job is not None and job.kind is JobKind.SYNTH_CHAPTER

    with capture_sql(db_engine) as captured:
        async with sm() as s:
            assert await queue.has_higher_priority_than(s, job, KINDS) is False
    async with sm() as s:
        plan = await explain(s, find(captured, r"jobs\.id != "))
    assert "ix_jobs_queued_priority_created_at" in plan.text, plan.text
    assert "jobs" not in plan.seq_scans, plan.text
