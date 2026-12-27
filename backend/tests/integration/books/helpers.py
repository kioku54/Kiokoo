"""Helpers for the parse_book / resegment tests."""

import asyncio
import contextlib
import hashlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.core.events import Event, listen
from app.core.storage import Storage
from app.jobs import priority, queue
from app.jobs.handlers.parse_book import mark_book_failed, parse_book
from app.jobs.handlers.resegment_book import resegment_book_job
from app.jobs.worker import Worker
from app.models import Book, BookFormat, BookStatus, Job, JobKind, JobStatus
from tests.integration.jobs.helpers import get_job, wait_until

SM = async_sessionmaker[AsyncSession]


def fast_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "worker_idle_poll_min_s": 0.02,
        "worker_idle_poll_max_s": 0.1,
        "job_backoff_base_s": 0.0,
        "worker_shutdown_grace_s": 1.0,
    }
    return Settings(**(base | overrides))


async def create_uploaded_book(sm: SM, storage: Storage, data: bytes, **values: Any) -> uuid.UUID:
    """Store ``data`` as the source of a new book in status ``uploaded``."""
    book_id = uuid.uuid4()
    book_format = values.pop("format", BookFormat.EPUB)
    key = f"books/{book_id}/source.{book_format.value}"
    await asyncio.to_thread(storage.put_bytes, key, data, "application/octet-stream")
    async with session_scope(sm) as s:
        s.add(
            Book(
                id=book_id,
                status=BookStatus.UPLOADED,
                source_key=key,
                source_sha=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                format=book_format,
                **{"title": "upload", **values},
            )
        )
    return book_id


async def enqueue_parse(sm: SM, book_id: uuid.UUID) -> int:
    async with session_scope(sm) as s:
        job = await queue.enqueue(
            s, JobKind.PARSE_BOOK, {"book_id": str(book_id)}, priority=priority.PARSE_BOOK
        )
        return job.id


async def run_parse(
    sm: SM, storage: Storage, book_id: uuid.UUID, settings: Settings | None = None
) -> JobStatus:
    """Enqueue ``parse_book`` and run it on an embedded worker until the job is done/failed."""
    job_id = await enqueue_parse(sm, book_id)
    worker = Worker(
        kinds=(JobKind.PARSE_BOOK,),
        sessionmaker=sm,
        storage=storage,
        settings=settings or fast_settings(),
        handlers={JobKind.PARSE_BOOK: parse_book},
        on_final_failure={JobKind.PARSE_BOOK: mark_book_failed},
    )
    task = asyncio.create_task(worker.run())

    async def finished() -> bool:
        return (await get_job(sm, job_id)).status in (JobStatus.DONE, JobStatus.FAILED)

    try:
        await wait_until(finished, within_s=15)
    finally:
        worker.stop()
        await asyncio.wait_for(task, 5)
    return (await get_job(sm, job_id)).status


async def run_resegments(
    sm: SM, storage: Storage, settings: Settings | None = None
) -> list[JobStatus]:
    """Run every queued ``resegment_book`` job on an embedded worker; their final statuses."""

    async def statuses() -> list[JobStatus]:
        async with sm() as s:
            rows = await s.scalars(
                select(Job.status).where(Job.kind == JobKind.RESEGMENT_BOOK).order_by(Job.id)
            )
            return list(rows)

    worker = Worker(
        kinds=(JobKind.RESEGMENT_BOOK,),
        sessionmaker=sm,
        storage=storage,
        settings=settings or fast_settings(),
        handlers={JobKind.RESEGMENT_BOOK: resegment_book_job},
    )
    task = asyncio.create_task(worker.run())

    async def finished() -> bool:
        return all(st in (JobStatus.DONE, JobStatus.FAILED) for st in await statuses())

    try:
        await wait_until(finished, within_s=30)
    finally:
        worker.stop()
        await asyncio.wait_for(task, 5)
    return await statuses()


@contextlib.asynccontextmanager
async def collect_events(url: str) -> AsyncIterator[list[Event]]:
    """Collect committed ``render_events`` while the block runs."""
    received: list[Event] = []
    connected = asyncio.Event()

    async def run() -> None:
        async for event in listen(url, on_connect=connected.set):
            received.append(event)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(connected.wait(), 5)
        yield received
        await asyncio.sleep(0.2)  # let the last notifications arrive
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
