"""``resegment_book``: recompute a book's segments after a lexicon edit (perf report R1).

Payload: ``{"book_id": "<uuid>"}``. Queued by ``PUT /lexicon`` (:func:`enqueue_resegment`) so
the request returns at once instead of re-reading and re-normalizing every affected book.

Runs :func:`~app.books.resegment.resegment_book` in one transaction with the job's completion:
changed segment rows are replaced, ``done`` chapters whose ``chapter_key`` changed become
``stale`` with a low-priority ``synth_chapter`` job (only the affected chapters are
re-rendered), and a ``book_resegmented`` event goes out on commit. A book that is no longer in
``review``/``ready`` (deleted, or re-parsed meanwhile) is skipped: ``parse_book`` reads the
current lexicon anyway. A source that no longer matches the chapters fails the job for good.
"""

from sqlalchemy import select

from app.books.lexicon import RESEGMENT_STATUSES
from app.books.resegment import ResegmentError, resegment_book
from app.core import events
from app.core.db import session_scope
from app.core.events import EventType
from app.core.logging import get_logger
from app.jobs import queue
from app.jobs.handlers.parse_book import payload_book_id
from app.jobs.queue import PermanentJobError
from app.jobs.registry import JobContext, register
from app.models import Book, JobKind

log = get_logger(__name__)


@register(JobKind.RESEGMENT_BOOK)
async def resegment_book_job(ctx: JobContext) -> None:
    book_id = payload_book_id(ctx.job.payload)
    async with session_scope(ctx.sessionmaker) as session:
        # Row lock first (``resegment_book`` takes it too): the status can't change under us.
        status = await session.scalar(
            select(Book.status).where(Book.id == book_id).with_for_update()
        )
        if status not in RESEGMENT_STATUSES:
            log.info("resegment_book.skip", book_id=str(book_id), status=status)
            await queue.complete(session, ctx.job)
            return
        try:
            result = await resegment_book(session, ctx.storage, ctx.settings, book_id)
        except ResegmentError as exc:
            raise PermanentJobError(str(exc)) from exc
        await events.notify(
            session,
            EventType.BOOK_RESEGMENTED,
            {
                "book_id": str(book_id),
                "chapters_changed": result.chapters_changed,
                "chapters_stale": result.chapters_stale,
            },
        )
        await queue.complete(session, ctx.job)
