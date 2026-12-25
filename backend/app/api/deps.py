"""Shared API dependencies: the per-request database session, settings and object storage."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.db import get_sessionmaker
from app.core.storage import Storage, get_storage


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Overridable in tests (``app.dependency_overrides[get_session_factory]``)."""
    return get_sessionmaker()


async def get_db_session(
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> AsyncIterator[AsyncSession]:
    """One session per request, one transaction: commit on success, roll back on any error.

    The commit runs before the response is sent, so a failed commit becomes a 500 instead of
    a success the database never saw. Code that must persist something before raising (e.g.
    a failed login attempt) may ``await session.commit()`` itself; a new transaction starts
    on the next statement.
    """
    async with factory() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
        await session.commit()


# scope="function": FastAPI's default ("request") runs the code after ``yield`` -- the commit --
# only once the response has been sent, so a client could act on a 200 (e.g. pause, then GET)
# before the write is visible, and a failed commit would still have answered 200.
DbSession = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
SettingsDep = Annotated[Settings, Depends(get_settings)]
StorageDep = Annotated[Storage, Depends(get_storage)]  # overridable: get_storage
