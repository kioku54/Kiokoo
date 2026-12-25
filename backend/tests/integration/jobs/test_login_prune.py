"""The scheduler's daily ``login_prune`` task."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.jobs import scheduler
from app.jobs.scheduler import TaskDeps
from app.models import LoginAttempt

pytestmark = pytest.mark.integration


async def test_login_prune_task(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    sm = db_sessionmaker
    async with session_scope(sm) as s:
        s.add_all(
            [
                LoginAttempt(ip="203.0.113.1", success=False),
                LoginAttempt(ip="203.0.113.2", success=True),
            ]
        )
        await s.flush()
        await s.execute(
            update(LoginAttempt)
            .where(LoginAttempt.ip == "203.0.113.1")
            .values(at=func.now() - timedelta(days=2))
        )

    settings = Settings()
    (task,) = [t for t in scheduler.default_tasks(settings) if t.name == "login_prune"]
    assert task.interval_s == 24 * 3600
    deps = TaskDeps(storage=None, settings=settings)  # type: ignore[arg-type]

    assert await scheduler.run_once(sm, task, deps) is True
    assert await scheduler.run_once(sm, task, deps) is False  # not due again for a day

    async with sm() as s:
        ips = [str(ip) for ip in await s.scalars(select(LoginAttempt.ip))]
    assert ips == ["203.0.113.2"]
