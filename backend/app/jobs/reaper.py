"""Maintenance work run periodically by :mod:`app.jobs.scheduler` (G12).

* :func:`reap_stale_jobs`: running jobs whose heartbeat is older than ``job_stale_after_s``
  (2 min) go back to ``queued`` without counting an attempt (architecture §7, step 4).
* :func:`cleanup_abandoned_uploads`: books stuck in ``uploading`` for 24 h are deleted and
  their ``books/{id}/`` prefix is removed by a ``delete_objects`` job (Part II §8).
* :func:`sweep_orphan_objects`: ``audio/`` objects not referenced by ``chapter_audio``
  (left over when a process died between upload and commit, Part II §6). Objects younger
  than ``orphan_sweep_min_age_s`` are never touched, so an assemble that uploaded but has not
  committed yet is safe. Dry-run (log only) by default.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.storage import Storage
from app.jobs import priority
from app.jobs.queue import bulk_transition, enqueue, release_chapters
from app.models import Book, BookStatus, ChapterAudio, Job, JobKind, JobStatus

log = get_logger(__name__)

AUDIO_PREFIX = "audio/"
_DELETE_BATCH = 1000


async def reap_stale_jobs(session: AsyncSession, *, stale_after_s: float) -> list[int]:
    """Requeue running jobs without a heartbeat for ``stale_after_s``. Returns their ids."""
    cutoff = func.now() - timedelta(seconds=stale_after_s)
    ids = await bulk_transition(
        session,
        func.coalesce(Job.heartbeat_at, Job.locked_at) < cutoff,
        JobStatus.QUEUED,
        [JobStatus.RUNNING],
        locked_at=None,
        heartbeat_at=None,
    )
    if ids:
        await release_chapters(session, ids)
        log.warning("reaper.requeued", job_ids=ids)
    return ids


async def cleanup_abandoned_uploads(
    session: AsyncSession, *, older_than_s: float
) -> list[uuid.UUID]:
    """Delete books stuck in ``uploading`` and enqueue the deletion of their objects."""
    result = await session.execute(
        delete(Book)
        .where(
            Book.status == BookStatus.UPLOADING,
            Book.created_at < func.now() - timedelta(seconds=older_than_s),
        )
        .returning(Book.id)
        .execution_options(synchronize_session=False)
    )
    book_ids = list(result.scalars())
    if book_ids:
        await enqueue(
            session,
            JobKind.DELETE_OBJECTS,
            {"prefixes": [f"books/{book_id}/" for book_id in book_ids]},
            priority=priority.MAINTENANCE,
        )
        log.info("cleanup.abandoned_uploads", book_ids=[str(b) for b in book_ids])
    return book_ids


def _list_keys_older_than(storage: Storage, prefix: str, cutoff: datetime) -> list[str]:
    keys: list[str] = []
    paginator = storage.internal.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=storage.bucket, Prefix=prefix):
        keys.extend(obj["Key"] for obj in page.get("Contents", []) if obj["LastModified"] < cutoff)
    return keys


def _delete_keys(storage: Storage, keys: list[str]) -> None:
    for i in range(0, len(keys), _DELETE_BATCH):
        batch = [{"Key": key} for key in keys[i : i + _DELETE_BATCH]]
        storage.internal.delete_objects(
            Bucket=storage.bucket, Delete={"Objects": batch, "Quiet": True}
        )


async def sweep_orphan_objects(
    session: AsyncSession,
    storage: Storage,
    *,
    min_age_s: float,
    dry_run: bool = True,
    prefix: str = AUDIO_PREFIX,
) -> list[str]:
    """Find (and unless ``dry_run``, delete) objects under ``prefix`` that no ``chapter_audio``
    row references as ``audio_key`` or ``timings_key``. Returns the orphan keys."""
    cutoff = datetime.now(UTC) - timedelta(seconds=min_age_s)
    rows = await session.execute(
        select(ChapterAudio.audio_key, ChapterAudio.timings_key).where(
            or_(ChapterAudio.audio_key.is_not(None), ChapterAudio.timings_key.is_not(None))
        )
    )
    referenced = {key for row in rows for key in row if key}
    keys = await asyncio.to_thread(_list_keys_older_than, storage, prefix, cutoff)
    orphans = [key for key in keys if key not in referenced]
    if orphans and not dry_run:
        await asyncio.to_thread(_delete_keys, storage, orphans)
    log.info("sweep.orphans", count=len(orphans), dry_run=dry_run, sample=orphans[:20])
    return orphans
