"""``synth_chapter`` (dispatcher role): render a chapter's missing segments on the TTS endpoint.

Payload ``{"render_id", "chapter_id"}``. The work is in :mod:`app.dispatch.dispatcher`; the
endpoint client comes from :func:`app.dispatch.dispatcher.get_endpoint_client` (tests replace
it with ``override_endpoint_client``).

When the job ends ``failed`` (rejected request such as ``quota_exceeded``/``auth_failed``, or
the last attempt), the queue has already moved the chapter to ``failed``; the final-failure
hook tells the Processing screen why with a ``render_failed`` event.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import events
from app.core.db import session_scope
from app.core.events import EventType
from app.core.logging import get_logger
from app.dispatch import dispatcher
from app.jobs.registry import JobContext, register
from app.models import Job, JobKind, Render
from app.tts.protocol import SYNTHESIS_FAILED, leading_error_code

log = get_logger(__name__)

REASON_MAX_CHARS = 300


async def mark_render_failed(
    job: Job, sessionmaker: async_sessionmaker[AsyncSession], error: BaseException
) -> None:
    """Final-failure hook: ``render_failed`` with the error code (e.g. ``quota_exceeded``)."""
    if job.render_id is None:
        return
    code = (
        getattr(error, "code", None)
        or leading_error_code(f"{type(error).__name__}: {error}")
        or SYNTHESIS_FAILED
    )
    async with session_scope(sessionmaker) as session:
        book_id: uuid.UUID | None = await session.scalar(
            select(Render.book_id).where(Render.id == job.render_id)
        )
        if book_id is None:
            return
        await events.notify(
            session,
            EventType.RENDER_FAILED,
            {
                "book_id": str(book_id),
                "render_id": str(job.render_id),
                "chapter_id": str(job.chapter_id) if job.chapter_id else None,
                "code": code,
                "reason": str(error)[:REASON_MAX_CHARS],
            },
        )
    log.warning("synth.render_failed", render_id=str(job.render_id), code=code)


@register(JobKind.SYNTH_CHAPTER, on_final_failure=mark_render_failed)
async def synth_chapter(ctx: JobContext) -> None:
    await dispatcher.synth_chapter(ctx, dispatcher.get_endpoint_client(ctx.settings))
