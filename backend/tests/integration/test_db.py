from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import make_engine, make_sessionmaker, session_scope

pytestmark = pytest.mark.integration


@pytest.fixture
async def sessionmaker(pg_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = make_engine(pg_url)
    yield make_sessionmaker(engine)
    await engine.dispose()


async def test_session_scope_commits(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(sessionmaker) as s:
        await s.execute(text("CREATE TABLE IF NOT EXISTS t_commit (v int)"))
        await s.execute(text("INSERT INTO t_commit VALUES (1)"))

    async with session_scope(sessionmaker) as s:
        assert (await s.execute(text("SELECT count(*) FROM t_commit"))).scalar_one() == 1


async def test_session_scope_rolls_back(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(sessionmaker) as s:
        await s.execute(text("CREATE TABLE IF NOT EXISTS t_rollback (v int)"))

    with pytest.raises(RuntimeError):
        async with session_scope(sessionmaker) as s:
            await s.execute(text("INSERT INTO t_rollback VALUES (1)"))
            raise RuntimeError("boom")

    async with session_scope(sessionmaker) as s:
        assert (await s.execute(text("SELECT count(*) FROM t_rollback"))).scalar_one() == 0
