"""Periodic tasks inside the ``worker`` role (G12).

A *locked* task runs in one transaction that first takes
``pg_try_advisory_xact_lock(<task lock id>)``: if another process holds it, this process skips
the round. Inside the lock it also checks the task's last run time (``settings`` row
``scheduler.<name>``), so across every process the task runs at most once per interval,
even after restarts (the weekly sweep does not run on every deploy). Work and bookkeeping
commit together; the lock is released at commit.

Unlocked tasks (queue metrics) run in every process on their own interval.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.ratelimit import prune_login_attempts
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.storage import Storage
from app.jobs import reaper
from app.jobs.metrics import refresh_queue_gauges
from app.models import Setting

log = get_logger(__name__)

MAX_TICK_S = 60.0


@dataclass(frozen=True)
class TaskDeps:
    storage: Storage
    settings: Settings


type TaskFunc = Callable[[AsyncSession, TaskDeps], Awaitable[object]]


@dataclass(frozen=True)
class PeriodicTask:
    name: str
    interval_s: float
    func: TaskFunc
    # Stable advisory lock key; None = unlocked, runs in every process.
    lock_id: int | None = None

    @property
    def tick_s(self) -> float:
        """How often a process tries the task (locked tasks re-check due-ness each tick)."""
        if self.lock_id is None:
            return self.interval_s
        return min(self.interval_s / 2, MAX_TICK_S)


# Advisory lock keys: "KIO" + task number. Never reuse or renumber.
_LOCK_BASE = 0x4B494F00
REAPER_LOCK = _LOCK_BASE + 1
UPLOAD_CLEANUP_LOCK = _LOCK_BASE + 2
ORPHAN_SWEEP_LOCK = _LOCK_BASE + 3
LOGIN_PRUNE_LOCK = _LOCK_BASE + 4


def _setting_key(task: PeriodicTask) -> str:
    return f"scheduler.{task.name}"


async def _is_due(session: AsyncSession, task: PeriodicTask) -> bool:
    value, now = (
        await session.execute(
            select(
                select(Setting.value).where(Setting.key == _setting_key(task)).scalar_subquery(),
                func.now(),
            )
        )
    ).one()
    if not isinstance(value, dict) or "last_run_at" not in value:
        return True
    last = datetime.fromisoformat(str(value["last_run_at"]))
    return (now - last).total_seconds() >= task.interval_s


async def _record_run(session: AsyncSession, task: PeriodicTask) -> None:
    now = await session.scalar(select(func.now()))
    assert now is not None
    value = {"last_run_at": now.isoformat()}
    await session.execute(
        pg_insert(Setting)
        .values(key=_setting_key(task), value=value)
        .on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": value, "updated_at": func.now()}
        )
    )


async def run_once(
    sessionmaker: async_sessionmaker[AsyncSession], task: PeriodicTask, deps: TaskDeps
) -> bool:
    """Run ``task`` if this process gets its lock and it is due. True if it ran."""
    async with sessionmaker() as session, session.begin():
        if task.lock_id is not None:
            locked = await session.scalar(select(func.pg_try_advisory_xact_lock(task.lock_id)))
            if not locked or not await _is_due(session, task):
                return False
        await task.func(session, deps)
        if task.lock_id is not None:
            await _record_run(session, task)
    return True


async def run_periodic(
    sessionmaker: async_sessionmaker[AsyncSession],
    tasks: Sequence[PeriodicTask],
    deps: TaskDeps,
    stop: asyncio.Event,
) -> None:
    """Run every task on its tick until ``stop`` is set. Errors are logged, never fatal."""

    async def loop(task: PeriodicTask) -> None:
        while not stop.is_set():
            try:
                await run_once(sessionmaker, task, deps)
            except Exception:
                log.exception("scheduler.task_failed", task=task.name)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=task.tick_s)

    await asyncio.gather(*(loop(task) for task in tasks))


# ---- The task table ---------------------------------------------------------------------------


async def _reap(session: AsyncSession, deps: TaskDeps) -> None:
    await reaper.reap_stale_jobs(session, stale_after_s=deps.settings.job_stale_after_s)


async def _cleanup_uploads(session: AsyncSession, deps: TaskDeps) -> None:
    await reaper.cleanup_abandoned_uploads(
        session, older_than_s=deps.settings.upload_abandon_after_s
    )


async def _sweep_orphans(session: AsyncSession, deps: TaskDeps) -> None:
    await reaper.sweep_orphan_objects(
        session,
        deps.storage,
        min_age_s=deps.settings.orphan_sweep_min_age_s,
        dry_run=deps.settings.orphan_sweep_dry_run,
    )


async def _prune_logins(session: AsyncSession, deps: TaskDeps) -> None:
    removed = await prune_login_attempts(session)
    log.info("scheduler.login_attempts_pruned", removed=removed)


async def _queue_metrics(session: AsyncSession, deps: TaskDeps) -> None:
    await refresh_queue_gauges(session)


def default_tasks(settings: Settings) -> list[PeriodicTask]:
    return [
        PeriodicTask("reaper", settings.reaper_interval_s, _reap, REAPER_LOCK),
        PeriodicTask(
            "upload_cleanup",
            settings.upload_cleanup_interval_s,
            _cleanup_uploads,
            UPLOAD_CLEANUP_LOCK,
        ),
        PeriodicTask(
            "orphan_sweep", settings.orphan_sweep_interval_s, _sweep_orphans, ORPHAN_SWEEP_LOCK
        ),
        PeriodicTask(
            "login_prune",
            settings.login_attempts_prune_interval_s,
            _prune_logins,
            LOGIN_PRUNE_LOCK,
        ),
        PeriodicTask("queue_metrics", settings.queue_metrics_interval_s, _queue_metrics),
    ]
