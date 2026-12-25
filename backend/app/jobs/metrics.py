"""Prometheus metrics of the job queue (architecture Part II §8, "minimal monitoring")."""

from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Job, JobKind, JobStatus

JOBS_QUEUED = Gauge("kioku_jobs_queued", "Jobs in status queued, by kind", ["kind"])
OLDEST_QUEUED_AGE = Gauge(
    "kioku_oldest_queued_age_seconds", "Age of the oldest queued job (0 when the queue is empty)"
)
JOBS_FAILED = Counter(
    "kioku_jobs_failed", "Jobs that reached status failed (attempts exhausted)", ["kind"]
)
JOB_RETRIES = Counter("kioku_job_retries", "Failed attempts that were re-queued", ["kind"])
JOB_DURATION = Histogram(
    "kioku_job_duration_seconds",
    "Wall time of one handler run (any outcome)",
    ["kind"],
    buckets=(0.1, 0.5, 1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600),
)


async def refresh_queue_gauges(session: AsyncSession) -> None:
    """Recompute ``kioku_jobs_queued`` and ``kioku_oldest_queued_age_seconds`` from the table."""
    rows = (
        await session.execute(
            select(
                Job.kind,
                func.count(),
                func.extract("epoch", func.now() - func.min(Job.created_at)),
            )
            .where(Job.status == JobStatus.QUEUED)
            .group_by(Job.kind)
        )
    ).all()
    counts = {kind: count for kind, count, _ in rows}
    for kind in JobKind:
        JOBS_QUEUED.labels(kind.value).set(counts.get(kind, 0))
    OLDEST_QUEUED_AGE.set(max((float(age) for *_, age in rows), default=0.0))
