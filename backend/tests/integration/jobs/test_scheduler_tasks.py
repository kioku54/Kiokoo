"""Every default periodic task runs against the real database and object storage (wiring of
settings into the reaper/cleanup/sweep/prune/metrics functions)."""

import pytest

from app.core.config import Settings
from app.core.storage import Storage
from app.jobs import scheduler
from app.jobs.scheduler import MAX_TICK_S, PeriodicTask, TaskDeps

from .test_worker import SM

pytestmark = pytest.mark.integration


async def test_every_default_task_runs(db_sessionmaker: SM, minio_storage: Storage) -> None:
    settings = Settings(orphan_sweep_dry_run=True)
    deps = TaskDeps(storage=minio_storage, settings=settings)
    for task in scheduler.default_tasks(settings):
        assert await scheduler.run_once(db_sessionmaker, task, deps), task.name
        if task.lock_id is not None:
            # Recorded as run: not due again before its interval, in any process.
            assert not await scheduler.run_once(db_sessionmaker, task, deps), task.name


async def _noop(session: object, deps: TaskDeps) -> None:
    return None


@pytest.mark.parametrize(
    ("task", "tick"),
    [
        (PeriodicTask("unlocked", 7.0, _noop), 7.0),  # runs in every process at its interval
        (PeriodicTask("locked", 10.0, _noop, lock_id=1), 5.0),  # re-checks due-ness twice
        (PeriodicTask("daily", 86400.0, _noop, lock_id=2), MAX_TICK_S),
    ],
)
def test_tick(task: PeriodicTask, tick: float) -> None:
    assert task.tick_s == tick
