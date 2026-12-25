"""G4: login rate limiting per client IP, backed by Postgres (shared by every uvicorn worker).

Every evaluated login attempt is stored in ``login_attempts``. Once an IP has
``max_failures`` failures inside the window, further attempts are refused (HTTP 429) without
checking credentials, until the oldest of those failures leaves the window. Refused attempts
are not recorded, so the block lifts on schedule even while a client keeps retrying.
"""

import math
from datetime import timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LoginAttempt


class RateLimitedError(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__("too many failed login attempts")
        self.retry_after_s = retry_after_s


async def lock_ip(session: AsyncSession, ip: str) -> None:
    """Serialise login attempts from one IP until the transaction ends (no check/record race)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"login:{ip}"}
    )


async def check_login_allowed(
    session: AsyncSession, ip: str, *, max_failures: int, window: timedelta
) -> None:
    """Raise ``RateLimitedError`` when ``ip`` already has ``max_failures`` recent failures."""
    # The max_failures-th most recent failure in the window: once it ages out, fewer than
    # max_failures remain.
    pivot = (
        select(LoginAttempt.at)
        .where(
            LoginAttempt.ip == ip,
            LoginAttempt.success.is_(False),
            LoginAttempt.at > func.now() - window,
        )
        .order_by(LoginAttempt.at.desc())
        .offset(max_failures - 1)
        .limit(1)
        .scalar_subquery()
    )
    remaining = (
        await session.execute(select(func.extract("epoch", pivot + window - func.now())))
    ).scalar_one_or_none()
    if remaining is not None:
        raise RateLimitedError(max(1, math.ceil(float(remaining))))


async def record_attempt(session: AsyncSession, ip: str, *, success: bool) -> None:
    session.add(LoginAttempt(ip=ip, success=success))
    await session.flush()


async def prune_login_attempts(
    session: AsyncSession, *, older_than: timedelta = timedelta(days=1)
) -> int:
    """Delete attempts older than ``older_than``; returns the number of rows removed.

    Meant to be called periodically by the scheduler.
    """
    result = await session.execute(
        delete(LoginAttempt).where(LoginAttempt.at < func.now() - older_than)
    )
    return result.rowcount  # pyright: ignore[reportAttributeAccessIssue]
