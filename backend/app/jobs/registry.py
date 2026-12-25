"""Job handler registry and the context passed to handlers.

Kept apart from :mod:`app.jobs.worker` because that module runs as ``__main__``
(``python -m app.jobs.worker``): a registry defined there would exist twice.

A handler is ``async def handler(ctx: JobContext) -> None``. It either finishes the job itself
in its own transaction (``queue.complete`` / ``queue.yield_back`` / ``queue.mark_cancelled``,
so its results commit atomically with the status), or simply returns, and the runtime marks
the job done. Raising fails the attempt (``queue.fail``; ``PermanentJobError`` fails the job
at once). Handlers must be idempotent and should check ``ctx.stopping`` (cheap) or
``await ctx.should_stop()`` (also reads pause/cancel from the database) between batches.

``register(kind, on_final_failure=hook)`` also registers ``async def hook(job, sessionmaker,
error)``: the runtime calls it once the job has ended in ``failed`` (a ``PermanentJobError``
or the last attempt), after that status is committed. The hook opens its own transaction to
record the failure on the job's subject (e.g. the book of ``parse_book``); its own errors are
logged and ignored.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import Storage
from app.jobs import queue
from app.models import Job, JobKind, Render


class StopReason(StrEnum):
    SHUTDOWN = "shutdown"  # SIGTERM/SIGINT: finish the current step, then yield_back
    LEASE_LOST = "lease_lost"  # reaped or finished elsewhere: return without touching the job
    CANCELLED = "cancelled"  # render cancelled: queue.mark_cancelled
    PAUSED = "paused"  # render paused: queue.yield_back


@dataclass
class JobContext:
    job: Job
    sessionmaker: async_sessionmaker[AsyncSession]
    storage: Storage
    settings: Settings
    shutdown: asyncio.Event = field(default_factory=asyncio.Event)
    lease_lost: bool = False

    @property
    def stopping(self) -> bool:
        """Shutdown requested or lease lost (no I/O)."""
        return self.shutdown.is_set() or self.lease_lost

    async def heartbeat(self) -> bool:
        """Refresh the job's heartbeat (the runtime does this every 30 s in the background).
        Returns False, and sets ``lease_lost``, if the job is no longer ours."""
        ok = await queue.heartbeat(self.sessionmaker, self.job)
        if not ok:
            self.lease_lost = True
        return ok

    async def stop_reason(self) -> StopReason | None:
        if self.shutdown.is_set():
            return StopReason.SHUTDOWN
        if self.lease_lost:
            return StopReason.LEASE_LOST
        if self.job.render_id is None:
            return None
        async with self.sessionmaker() as session:
            row = (
                await session.execute(
                    select(Render.paused, Render.cancelled_at).where(
                        Render.id == self.job.render_id
                    )
                )
            ).one_or_none()
        if row is None or row.cancelled_at is not None:
            return StopReason.CANCELLED
        return StopReason.PAUSED if row.paused else None

    async def should_stop(self) -> bool:
        """Shutdown, lost lease, or the job's render was paused or cancelled."""
        return await self.stop_reason() is not None


type Handler = Callable[[JobContext], Awaitable[None]]
type FinalFailureHook = Callable[
    [Job, async_sessionmaker[AsyncSession], BaseException], Awaitable[None]
]

HANDLERS: dict[JobKind, Handler] = {}
FINAL_FAILURE_HOOKS: dict[JobKind, FinalFailureHook] = {}


def register(
    kind: JobKind, *, on_final_failure: FinalFailureHook | None = None
) -> Callable[[Handler], Handler]:
    """Register the handler of ``kind`` (and its optional final-failure hook) globally."""

    def decorator(handler: Handler) -> Handler:
        if kind in HANDLERS and HANDLERS[kind] is not handler:
            raise ValueError(f"a handler for {kind} is already registered")
        HANDLERS[kind] = handler
        if on_final_failure is not None:
            FINAL_FAILURE_HOOKS[kind] = on_final_failure
        return handler

    return decorator


def load_handlers() -> dict[JobKind, Handler]:
    """Import every handler module (they register on import) and return the registry."""
    import app.jobs.handlers  # noqa: F401

    return HANDLERS
