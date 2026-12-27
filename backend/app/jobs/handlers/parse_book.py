"""``parse_book`` (architecture §3 stages 2 and 4): source -> metadata, chapters, segments.

Payload: ``{"book_id": "<uuid>"}``. Runs only for a book in ``uploaded``; any other status
means an earlier run already finished (or the book failed), so the job just completes.

Steps: read the source from MinIO, check its sha256 against ``books.source_sha`` (G2), check
its bytes match the declared format (EPUB, PDF or TXT), parse and segment it (in a thread),
upload the cover, then in one transaction fill the metadata, replace the book's chapters and
segments, move the book to ``review``, emit ``book_ready_for_review`` and complete the job.

When the job ends in ``failed`` (a permanent error, or the last retry of a transient one) the
``on_final_failure`` hook moves the book to ``failed`` and emits ``book_failed``
(``{book_id, reason, code}``; ``code`` is the ingest error code, e.g. ``pdf_no_text_layer``,
``pdf_encrypted``, ``book_too_long``, or ``parse_failed`` for other failures).
"""

import asyncio
import hashlib
import uuid
from typing import Any

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.books.lexicon import load_lexicon
from app.books.segments import DEFAULT_LANGUAGE, build_book_segments, intro_text, segment_rows
from app.core import events
from app.core.db import session_scope
from app.core.events import EventType
from app.core.logging import get_logger
from app.core.states import IllegalTransition, transition
from app.ingest import IngestError, ParsedBook, parse_book_file
from app.jobs import queue
from app.jobs.queue import PermanentJobError
from app.jobs.registry import JobContext, register
from app.models import Book, BookFormat, BookStatus, Chapter, Job, JobKind, Segment

log = get_logger(__name__)

REASON_MAX_CHARS = 500
TRANSIENT_REASON = "The book could not be processed. Please try again later."


def cover_key(book_id: uuid.UUID) -> str:
    return f"books/{book_id}/cover.jpg"


def payload_book_id(payload: dict[str, Any]) -> uuid.UUID:
    try:
        return uuid.UUID(str(payload["book_id"]))
    except (KeyError, ValueError) as exc:
        raise PermanentJobError("payload.book_id must be a UUID") from exc


async def mark_book_failed(
    job: Job, sessionmaker: async_sessionmaker[AsyncSession], error: BaseException
) -> None:
    """Final-failure hook: ``uploaded -> failed`` and ``book_failed``."""
    try:
        book_id = payload_book_id(job.payload)
    except PermanentJobError:
        return
    reason = str(error) if isinstance(error, PermanentJobError) else TRANSIENT_REASON
    reason = reason[:REASON_MAX_CHARS]
    cause = error.__cause__
    code = cause.code if isinstance(cause, IngestError) else "parse_failed"
    async with session_scope(sessionmaker) as session:
        try:
            await transition(session, Book, book_id, BookStatus.FAILED)
        except IllegalTransition as exc:
            log.warning("parse_book.not_failed", book_id=str(book_id), error=str(exc))
            return
        await events.notify(
            session,
            EventType.BOOK_FAILED,
            {"book_id": str(book_id), "reason": reason, "code": code},
        )
    log.info("parse_book.book_failed", book_id=str(book_id), reason=reason, code=code)


def _parse(
    data: bytes, source_sha: str, book_format: BookFormat, fallback_title: str
) -> ParsedBook:
    if hashlib.sha256(data).hexdigest() != source_sha.lower():
        raise PermanentJobError("The uploaded file does not match its checksum.")
    try:
        # The title set at init (from the file name) is the fallback when the file has none.
        return parse_book_file(
            data,
            expected=book_format.value,
            filename=f"{fallback_title}.{book_format.value}",
        )
    except IngestError as exc:
        raise PermanentJobError(str(exc)) from exc


@register(JobKind.PARSE_BOOK, on_final_failure=mark_book_failed)
async def parse_book(ctx: JobContext) -> None:
    book_id = payload_book_id(ctx.job.payload)
    async with ctx.sessionmaker() as session:
        book = await session.get(Book, book_id)
        if book is None or book.status != BookStatus.UPLOADED:
            status = None if book is None else book.status
            log.info("parse_book.skip", book_id=str(book_id), status=status)
            return
        lexicon = await load_lexicon(session, book_id)
        source_key, source_sha, spoken_title = book.source_key, book.source_sha, book.spoken_title
        fallback_title, book_format = book.title, book.format

    data = await asyncio.to_thread(ctx.storage.get_bytes, source_key)
    parsed = await asyncio.to_thread(_parse, data, source_sha, book_format, fallback_title)
    meta = parsed.metadata
    language = meta.language or DEFAULT_LANGUAGE
    drafts = await asyncio.to_thread(
        build_book_segments,
        parsed.chapters,
        settings=ctx.settings,
        lexicon=lexicon,
        intro=intro_text(meta.title, spoken_title, meta.authors),
        language=language,
    )

    cover: str | None = None
    if meta.cover is not None:
        cover = cover_key(book_id)
        await asyncio.to_thread(
            ctx.storage.put_bytes, cover, meta.cover.data, meta.cover.media_type
        )

    async with session_scope(ctx.sessionmaker) as session:
        try:
            await transition(
                session,
                Book,
                book_id,
                BookStatus.REVIEW,
                extra_values={
                    "title": meta.title,
                    "authors": list(meta.authors),
                    "language": language,
                    "description": meta.description,
                    "publisher": meta.publisher,
                    "published_year": meta.published_year,
                    "isbn": meta.isbn,
                    "series": meta.series,
                    "series_index": meta.series_index,
                    "tags": list(meta.tags),
                    "cover_key": cover,
                    "metadata_extracted": meta.to_extracted_json(),
                },
            )
        except IllegalTransition as exc:  # changed meanwhile (e.g. a concurrent run finished)
            log.info("parse_book.skip", book_id=str(book_id), error=str(exc))
            return
        await session.execute(delete(Chapter).where(Chapter.book_id == book_id))
        ids = await session.execute(
            insert(Chapter).returning(Chapter.idx, Chapter.id),
            [
                {
                    "book_id": book_id,
                    "idx": c.idx,
                    "title": c.title,
                    "group_title": c.group_title,
                    "source_href": c.source_href,
                    "char_count": c.char_count,
                }
                for c in parsed.chapters
            ],
        )
        chapter_ids = {idx: chapter_id for idx, chapter_id in ids}
        rows = [
            row
            for chapter, chapter_drafts in zip(parsed.chapters, drafts, strict=True)
            for row in segment_rows(chapter_ids[chapter.idx], chapter_drafts)
        ]
        if rows:
            await session.execute(insert(Segment), rows)
        await events.notify(
            session,
            EventType.BOOK_READY_FOR_REVIEW,
            {"book_id": str(book_id), "chapters": len(parsed.chapters)},
        )
        await queue.complete(session, ctx.job)
    log.info(
        "parse_book.done", book_id=str(book_id), chapters=len(parsed.chapters), segments=len(rows)
    )
