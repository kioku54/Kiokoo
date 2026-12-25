"""Postgres job queue (architecture §7, Part II §4 and §6).

At-least-once delivery: handlers must be idempotent. Jobs are claimed with
``FOR UPDATE SKIP LOCKED``; the claim sets ``locked_at`` (the *lease*) and ``heartbeat_at``.

Rules:

* ``attempts`` counts failures, not claims: it is incremented by :func:`fail` only. A yield
  (:func:`yield_back`), a graceful-shutdown requeue and a reaper requeue leave it unchanged.
* Single-row status changes go through :func:`app.core.states.transition`. Bulk changes
  (:func:`cancel_render`, :func:`retry_failed`, the reaper) use one ``UPDATE`` restricted to
  statuses that the state machine allows to move to the target (:func:`bulk_transition`).
* :func:`complete`, :func:`yield_back` and :func:`mark_cancelled` run in the *caller's*
  session, so a handler commits its results, the job status, follow-up jobs and NOTIFYs in one
  transaction. :func:`claim`, :func:`heartbeat` and :func:`fail` open their own short
  transactions.
* Lease check: operations on a running job first lock its row and verify that ``locked_at``
  still equals the lease from :func:`claim`; otherwise the job was reaped (and maybe claimed
  again) and :class:`LeaseLost` is raised.
* ``chapter_audio`` follows the job when it stops without finishing (:func:`release_chapters`):
  a ``synth_chapter`` job going back to ``queued`` (yield, retry backoff, reaper, shutdown) or
  ``cancelled`` returns its chapter from ``synthesizing`` to ``pending``; a queued
  ``assemble_chapter`` job cancelled with its render returns its chapter from ``assembling`` to
  ``pending`` (resuming the render synthesizes it again, all from cache, then assembles); a job
  that ends in ``failed`` moves its chapter from ``synthesizing``/``assembling`` to ``failed``.
  These are guarded bulk updates, so a handler that already moved the chapter is not affected.
* Naive datetimes passed in are taken as UTC (the columns are ``timestamptz``).
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.core.events import JOB_EVENTS, Event, notify_event, pg_notify
from app.core.logging import get_logger
from app.core.states import CHAPTER_AUDIO, JOB, transition
from app.jobs.metrics import JOB_RETRIES, JOBS_FAILED
from app.models import ChapterAudio, ChapterAudioStatus, Job, JobKind, JobStatus, Render

log = get_logger(__name__)

ACTIVE_STATUSES = (JobStatus.QUEUED, JobStatus.RUNNING)
ERROR_MAX_CHARS = 2000
WAKE_ALL = "*"  # job_events payload that wakes workers of every kind


class PermanentJobError(Exception):
    """Raised by a handler when retrying cannot help: the job fails without further attempts."""


class LeaseLost(Exception):
    """The job is no longer running under this worker's lease (reaped, cancelled, finished)."""

    def __init__(self, job_id: int, status: JobStatus | None) -> None:
        self.job_id = job_id
        self.status = status
        super().__init__(f"job {job_id}: lease lost (status {status})")


@dataclass(frozen=True)
class NextJob:
    """A follow-up job created by :func:`complete` in the same transaction."""

    kind: JobKind
    payload: Mapping[str, Any]
    priority: int
    render_id: uuid.UUID | None = None
    chapter_id: uuid.UUID | None = None
    run_after: datetime | None = None
    unique: bool = False  # use enqueue_unique


_CA = ChapterAudioStatus
# (job kind, new job status) -> (chapter_audio statuses to move from, chapter_audio target)
_CHAPTER_RELEASE: dict[tuple[JobKind, JobStatus], tuple[tuple[_CA, ...], _CA]] = {
    (JobKind.SYNTH_CHAPTER, JobStatus.QUEUED): ((_CA.SYNTHESIZING,), _CA.PENDING),
    (JobKind.SYNTH_CHAPTER, JobStatus.CANCELLED): ((_CA.SYNTHESIZING,), _CA.PENDING),
    (JobKind.SYNTH_CHAPTER, JobStatus.FAILED): ((_CA.SYNTHESIZING,), _CA.FAILED),
    (JobKind.ASSEMBLE_CHAPTER, JobStatus.CANCELLED): ((_CA.ASSEMBLING,), _CA.PENDING),
    (JobKind.ASSEMBLE_CHAPTER, JobStatus.FAILED): ((_CA.ASSEMBLING,), _CA.FAILED),
}
for _sources, _target in _CHAPTER_RELEASE.values():
    for _source in _sources:
        if not CHAPTER_AUDIO.can_transition(_source, _target):
            raise RuntimeError(f"chapter_audio: {_source} -> {_target} is not an edge")


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _error_text(error: BaseException | str) -> str:
    text = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    return text if len(text) <= ERROR_MAX_CHARS else text[: ERROR_MAX_CHARS - 1] + "…"


def _eq_or_null(column: Any, value: Any) -> ColumnElement[bool]:
    return column.is_(None) if value is None else column == value


async def release_chapters(session: AsyncSession, job_ids: Sequence[int]) -> int:
    """Move the ``chapter_audio`` rows of ``job_ids`` to match their jobs' current status
    (see the module docstring). Returns the number of chapter rows changed."""
    if not job_ids:
        return 0
    jobs = (
        await session.execute(
            select(Job.kind, Job.status, Job.render_id, Job.chapter_id).where(
                Job.id.in_(list(job_ids)),
                Job.render_id.is_not(None),
                Job.chapter_id.is_not(None),
            )
        )
    ).all()
    changed = 0
    for kind, status, render_id, chapter_id in jobs:
        rule = _CHAPTER_RELEASE.get((kind, status))
        if rule is None:
            continue
        sources, target = rule
        result = await session.execute(
            update(ChapterAudio)
            .where(
                ChapterAudio.render_id == render_id,
                ChapterAudio.chapter_id == chapter_id,
                ChapterAudio.status.in_(list(sources)),
            )
            .values(status=target)
            .returning(ChapterAudio.chapter_id)
            .execution_options(synchronize_session=False)
        )
        changed += len(result.all())
    return changed


# ---- Enqueue ----------------------------------------------------------------------------------


async def enqueue(
    session: AsyncSession,
    kind: JobKind,
    payload: Mapping[str, Any],
    *,
    priority: int,
    render_id: uuid.UUID | None = None,
    chapter_id: uuid.UUID | None = None,
    run_after: datetime | None = None,
) -> Job:
    """Insert a queued job in the caller's transaction and wake idle workers on commit.

    Use the constants and functions of :mod:`app.jobs.priority` for ``priority``.
    """
    values: dict[str, Any] = {
        "kind": kind,
        "payload": dict(payload),
        "priority": priority,
        "render_id": render_id,
        "chapter_id": chapter_id,
    }
    if run_after is not None:
        values["run_after"] = _as_utc(run_after)
    job = (await session.execute(insert(Job).values(**values).returning(Job))).scalar_one()
    await pg_notify(session, JOB_EVENTS, kind.value)
    return job


async def enqueue_unique(
    session: AsyncSession,
    kind: JobKind,
    payload: Mapping[str, Any],
    *,
    priority: int,
    render_id: uuid.UUID | None = None,
    chapter_id: uuid.UUID | None = None,
    run_after: datetime | None = None,
) -> Job | None:
    """Like :func:`enqueue`, but do nothing (return None) if a queued or running job with the
    same ``kind``, ``render_id`` and ``chapter_id`` exists.

    Concurrent callers are serialized by a transaction-level advisory lock on that triple, so
    two transactions cannot both insert. Use it for ``synth_chapter`` and ``assemble_chapter``.
    """
    key = f"jobs.unique:{kind.value}:{render_id}:{chapter_id}"
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    existing = await session.scalar(
        select(Job.id)
        .where(
            Job.kind == kind,
            _eq_or_null(Job.render_id, render_id),
            _eq_or_null(Job.chapter_id, chapter_id),
            Job.status.in_(ACTIVE_STATUSES),
        )
        .limit(1)
    )
    if existing is not None:
        return None
    return await enqueue(
        session,
        kind,
        payload,
        priority=priority,
        render_id=render_id,
        chapter_id=chapter_id,
        run_after=run_after,
    )


# ---- Claim and lease --------------------------------------------------------------------------


def claimable(kinds: Sequence[JobKind]) -> ColumnElement[bool]:
    """Queued, due, of ``kinds``, and not belonging to a paused or cancelled render."""
    halted = exists().where(
        Render.id == Job.render_id,
        or_(Render.paused, Render.cancelled_at.is_not(None)),
    )
    return and_(
        Job.status == JobStatus.QUEUED,
        Job.run_after <= func.now(),
        Job.kind.in_(list(kinds)),
        ~halted,
    )


async def claim(
    sessionmaker: async_sessionmaker[AsyncSession],
    kinds: Sequence[JobKind],
    worker_id: str,
) -> Job | None:
    """Claim the most urgent claimable job (lowest priority, then oldest) in one short
    transaction, or return None. The returned job is detached and fully loaded; its
    ``locked_at`` is the lease used by the other functions of this module.
    """
    async with sessionmaker() as session, session.begin():
        job_id = await session.scalar(
            select(Job.id)
            .where(claimable(kinds))
            .order_by(Job.priority, Job.created_at, Job.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job_id is None:
            return None
        job = await transition(
            session,
            Job,
            job_id,
            JobStatus.RUNNING,
            extra_values={"locked_at": func.now(), "heartbeat_at": func.now()},
        )
        session.expunge(job)
    log.info("job.claimed", job_id=job.id, kind=job.kind, priority=job.priority, worker=worker_id)
    return job


async def heartbeat(sessionmaker: async_sessionmaker[AsyncSession], job: Job) -> bool:
    """Refresh ``heartbeat_at``. False if the job is no longer running under this lease."""
    async with sessionmaker() as session, session.begin():
        row = await session.scalar(
            update(Job)
            .where(
                Job.id == job.id,
                Job.status == JobStatus.RUNNING,
                _eq_or_null(Job.locked_at, job.locked_at),
            )
            .values(heartbeat_at=func.now())
            .returning(Job.id)
        )
    return row is not None


async def _lock_owned(session: AsyncSession, job: Job) -> Job:
    """Lock the job row; raise :class:`LeaseLost` unless it is running under ``job``'s lease."""
    # Read the lease first: if ``job`` is attached to ``session``, populate_existing refreshes it.
    job_id, lease = job.id, job.locked_at
    row = (
        await session.execute(
            select(Job)
            .where(Job.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None or row.status != JobStatus.RUNNING:
        raise LeaseLost(job_id, row.status if row else None)
    if lease is not None and row.locked_at != lease:
        raise LeaseLost(job_id, row.status)
    return row


# ---- Finishing a run --------------------------------------------------------------------------


async def complete(
    session: AsyncSession,
    job: Job,
    *,
    next_jobs: Iterable[NextJob] = (),
    events: Iterable[Event] = (),
) -> Job:
    """Mark ``job`` done, enqueue ``next_jobs`` and queue ``events`` in the caller's
    transaction: results, job status and NOTIFYs commit (or roll back) together.
    """
    await _lock_owned(session, job)
    done = await transition(session, Job, job.id, JobStatus.DONE)
    for nj in next_jobs:
        add = enqueue_unique if nj.unique else enqueue
        await add(
            session,
            nj.kind,
            nj.payload,
            priority=nj.priority,
            render_id=nj.render_id,
            chapter_id=nj.chapter_id,
            run_after=nj.run_after,
        )
    for event in events:
        await notify_event(session, event)
    return done


async def fail(
    sessionmaker: async_sessionmaker[AsyncSession],
    job: Job,
    error: BaseException | str,
    *,
    max_attempts: int | None = None,
    backoff_base_s: float | None = None,
    permanent: bool = False,
) -> JobStatus | None:
    """Record a failed attempt in its own transaction.

    ``attempts += 1``; below ``max_attempts`` the job is re-queued with
    ``run_after = now() + backoff_base_s * 2**(attempts - 1)`` (30 s, 60 s, ...), otherwise (or
    if ``permanent``) it becomes ``failed``. ``last_error`` keeps a truncated message. Returns
    the new status, or None if the lease was already lost (nothing changed).
    """
    settings = get_settings()
    max_attempts = max_attempts or settings.job_max_attempts
    base = settings.job_backoff_base_s if backoff_base_s is None else backoff_base_s
    text = _error_text(error)
    async with sessionmaker() as session, session.begin():
        try:
            row = await _lock_owned(session, job)
        except LeaseLost as exc:
            log.warning("job.fail_ignored", job_id=job.id, status=exc.status, error=text)
            return None
        attempts = row.attempts + 1
        values: dict[str, Any] = {"attempts": attempts, "last_error": text}
        if permanent or attempts >= max_attempts:
            await transition(session, Job, job.id, JobStatus.FAILED, extra_values=values)
            await release_chapters(session, [job.id])
            JOBS_FAILED.labels(job.kind.value).inc()
            log.error("job.failed", job_id=job.id, kind=job.kind, attempts=attempts, error=text)
            return JobStatus.FAILED
        delay = timedelta(seconds=base * 2 ** (attempts - 1))
        values |= {"run_after": func.now() + delay, "locked_at": None, "heartbeat_at": None}
        await transition(session, Job, job.id, JobStatus.QUEUED, extra_values=values)
        await release_chapters(session, [job.id])
    JOB_RETRIES.labels(job.kind.value).inc()
    log.warning(
        "job.retry", job_id=job.id, kind=job.kind, attempts=attempts, delay_s=delay.total_seconds()
    )
    return JobStatus.QUEUED


async def yield_back(session: AsyncSession, job: Job) -> Job:
    """Return a running job to the queue without counting an attempt (higher-priority work is
    waiting, the render was paused, or the worker is shutting down)."""
    await _lock_owned(session, job)
    queued = await transition(
        session,
        Job,
        job.id,
        JobStatus.QUEUED,
        extra_values={"locked_at": None, "heartbeat_at": None},
    )
    await release_chapters(session, [job.id])
    await pg_notify(session, JOB_EVENTS, job.kind.value)
    return queued


async def mark_cancelled(session: AsyncSession, job: Job) -> Job:
    """Stop a running job whose render was cancelled (call after the current batch)."""
    await _lock_owned(session, job)
    cancelled = await transition(session, Job, job.id, JobStatus.CANCELLED)
    await release_chapters(session, [job.id])
    return cancelled


async def finish_if_running(sessionmaker: async_sessionmaker[AsyncSession], job: Job) -> bool:
    """Mark ``job`` done if it is still running under its lease (the runtime calls this when a
    handler returns without finishing the job itself). True if it was marked done."""
    async with sessionmaker() as session, session.begin():
        try:
            await complete(session, job)
        except LeaseLost:
            return False
    return True


async def requeue_if_running(sessionmaker: async_sessionmaker[AsyncSession], job: Job) -> bool:
    """:func:`yield_back` in its own transaction, if the lease is still held."""
    async with sessionmaker() as session, session.begin():
        try:
            await yield_back(session, job)
        except LeaseLost:
            return False
    return True


# ---- Scheduling decisions ---------------------------------------------------------------------


async def has_higher_priority_than(
    session: AsyncSession, job: Job, kinds: Sequence[JobKind] | None = None
) -> bool:
    """Is a claimable job of ``kinds`` (default: ``job.kind``) with a strictly lower priority
    value waiting? Compares with ``job``'s current priority in the database, so a
    :func:`reprioritize` of the running job is taken into account.

    The dispatcher passes its role's kinds so a ``voice_preview`` preempts ``synth_chapter``.
    """
    own = aliased(Job)
    own_priority = select(own.priority).where(own.id == job.id).scalar_subquery()
    found = await session.scalar(
        select(Job.id)
        .where(
            claimable(kinds or (job.kind,)),
            Job.id != job.id,
            Job.priority < func.coalesce(own_priority, job.priority),
        )
        # Same order as the claim index: Postgres then walks ix_jobs_queued_priority_created_at
        # from the lowest priority and stops at the bound. Without it the planner cannot
        # estimate the subquery bound and scans the whole jobs table, history included.
        .order_by(Job.priority, Job.created_at)
        .limit(1)
    )
    return found is not None


async def is_cancelled(session: AsyncSession, job: Job) -> bool:
    """Was ``job``'s render cancelled? (False for jobs without a render.)"""
    if job.render_id is None:
        return False
    cancelled_at = await session.scalar(
        select(Render.cancelled_at).where(Render.id == job.render_id)
    )
    return cancelled_at is not None


async def is_paused(session: AsyncSession, job: Job) -> bool:
    """Is ``job``'s render paused? (False for jobs without a render.)"""
    if job.render_id is None:
        return False
    return bool(await session.scalar(select(Render.paused).where(Render.id == job.render_id)))


# ---- Bulk operations (Processing screen, G9) --------------------------------------------------


async def bulk_transition(
    session: AsyncSession,
    where: ColumnElement[bool],
    to: JobStatus,
    from_: Sequence[JobStatus],
    **values: Any,
) -> list[int]:
    """``UPDATE jobs SET status = :to WHERE <where> AND status IN :from_`` for many rows.

    Every ``from_ -> to`` must be an edge of the job state machine. Returns the updated ids.
    """
    for source in from_:
        if not JOB.can_transition(source, to):
            raise ValueError(f"jobs.status: {source} -> {to} is not an allowed transition")
    result = await session.execute(
        update(Job)
        .where(where, Job.status.in_(list(from_)))
        .values(status=to, **values)
        .returning(Job.id)
        .execution_options(synchronize_session=False)
    )
    return list(result.scalars())


async def cancel_render(session: AsyncSession, render_id: uuid.UUID) -> list[int]:
    """Cancel a render: set ``renders.cancelled_at`` and cancel its queued jobs.

    Running jobs are not touched: their handler sees :func:`is_cancelled` after the current
    batch and calls :func:`mark_cancelled`. Returns the ids of the cancelled queued jobs.

    The chapters of cancelled ``assemble_chapter`` jobs leave ``assembling`` (see
    :func:`release_chapters`): otherwise nothing would ever assemble them after a resume.
    """
    await session.execute(
        update(Render)
        .where(Render.id == render_id, Render.cancelled_at.is_(None))
        .values(cancelled_at=func.now())
    )
    ids = await bulk_transition(
        session, Job.render_id == render_id, JobStatus.CANCELLED, [JobStatus.QUEUED]
    )
    await release_chapters(session, ids)
    return ids


async def pause_book(session: AsyncSession, book_id: uuid.UUID, paused: bool) -> int:
    """Pause or resume every render of a book (G9). Returns the number of renders changed.

    Paused renders' queued jobs are not claimed; running ones stop after the current batch
    (their handler checks :func:`is_paused` and calls :func:`yield_back`).
    """
    result = await session.execute(
        update(Render)
        .where(Render.book_id == book_id, Render.paused.is_not(paused))
        .values(paused=paused)
        .returning(Render.id)
    )
    changed = len(result.all())
    if changed and not paused:
        await pg_notify(session, JOB_EVENTS, WAKE_ALL)
    return changed


async def reprioritize(
    session: AsyncSession,
    *,
    render_id: uuid.UUID,
    priority: int,
    chapter_ids: Sequence[uuid.UUID] | None = None,
    kinds: Sequence[JobKind] | None = None,
    allow_demote: bool = False,
) -> int:
    """Set ``priority`` on the render's queued and running jobs (optionally only for
    ``chapter_ids`` / ``kinds``). By default it only promotes: jobs whose priority value is
    already lower than or equal to ``priority`` are left alone. Returns the number of jobs
    changed.
    """
    conditions: list[ColumnElement[bool]] = [
        Job.render_id == render_id,
        Job.status.in_(ACTIVE_STATUSES),
        Job.priority != priority,
    ]
    if chapter_ids is not None:
        conditions.append(Job.chapter_id.in_(list(chapter_ids)))
    if kinds is not None:
        conditions.append(Job.kind.in_(list(kinds)))
    if not allow_demote:
        conditions.append(Job.priority > priority)
    result = await session.execute(
        update(Job)
        .where(*conditions)
        .values(priority=priority)
        .returning(Job.id)
        .execution_options(synchronize_session=False)
    )
    return len(result.all())


async def retry_failed(
    session: AsyncSession,
    *,
    render_id: uuid.UUID | None = None,
    book_id: uuid.UUID | None = None,
) -> list[int]:
    """Re-queue failed jobs of a render, or of every render of a book plus the book's own jobs
    (those whose payload has ``"book_id"``, e.g. ``parse_book``). Resets ``attempts``.

    ``chapter_audio`` rows in ``failed`` are not touched here (the API does that, M1.9).
    """
    if (render_id is None) == (book_id is None):
        raise ValueError("pass exactly one of render_id or book_id")
    if render_id is not None:
        where = Job.render_id == render_id
    else:
        where = or_(
            Job.render_id.in_(select(Render.id).where(Render.book_id == book_id)),
            Job.payload["book_id"].astext == str(book_id),
        )
    ids = await bulk_transition(
        session,
        where,
        JobStatus.QUEUED,
        [JobStatus.FAILED],
        attempts=0,
        run_after=func.now(),
        locked_at=None,
        heartbeat_at=None,
    )
    if ids:
        await pg_notify(session, JOB_EVENTS, WAKE_ALL)
    return ids
