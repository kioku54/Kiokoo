"""Pronunciation lexicon (table ``lexicon``): the effective lexicon of a book, and edits."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.storage import Storage
from app.models import Book, BookStatus
from app.models import Lexicon as LexiconRow
from app.textnorm import Lexicon

log = get_logger(__name__)


async def load_lexicon(session: AsyncSession, book_id: uuid.UUID) -> Lexicon:
    """Global entries (``book_id`` NULL), overridden by the book's own entries."""
    rows = (
        await session.scalars(
            select(LexiconRow)
            .where((LexiconRow.book_id.is_(None)) | (LexiconRow.book_id == book_id))
            .order_by(LexiconRow.id)
        )
    ).all()
    global_entries = [(r.term, r.spoken) for r in rows if r.book_id is None]
    book_entries = [(r.term, r.spoken) for r in rows if r.book_id is not None]
    return Lexicon.merged(global_entries, book_entries)


async def list_entries(session: AsyncSession, book_id: uuid.UUID | None) -> list[LexiconRow]:
    """Entries of one scope: the book's own (``book_id``) or the global ones (None)."""
    scope = LexiconRow.book_id.is_(None) if book_id is None else LexiconRow.book_id == book_id
    return list(await session.scalars(select(LexiconRow).where(scope).order_by(LexiconRow.id)))


@dataclass(frozen=True)
class LexiconUpdate:
    entries: list[LexiconRow]
    books_resegmented: int
    chapters_stale: int


RESEGMENT_STATUSES = (BookStatus.REVIEW, BookStatus.READY)


async def replace_entries(
    session: AsyncSession,
    storage: Storage,
    settings: Settings,
    book_id: uuid.UUID | None,
    entries: Sequence[tuple[str, str]],
) -> LexiconUpdate:
    """Replace the entries of one scope, then resegment the affected books (Part II §6).

    A book edit resegments that book; a global edit resegments every book in ``review`` or
    ``ready`` (books still uploading or parsing pick up the lexicon when ``parse_book`` runs).
    Chapters whose ``chapter_key`` changed become ``stale`` with a low-priority job. Everything
    runs in the caller's transaction, so the edit and its consequences commit together.

    Cost: each resegment re-reads the book's source EPUB from object storage and re-normalizes
    it. That is fine for a single-user library of a few hundred books; a large library would
    want a background job instead.
    """
    # Imported here: ``resegment`` itself depends on this module's ``load_lexicon``.
    from app.books.resegment import ResegmentError, resegment_book

    scope = LexiconRow.book_id.is_(None) if book_id is None else LexiconRow.book_id == book_id
    await session.execute(delete(LexiconRow).where(scope))
    if entries:
        await session.execute(
            insert(LexiconRow),
            [{"book_id": book_id, "term": t, "spoken": s} for t, s in entries],
        )

    affected = select(Book.id).where(Book.status.in_(RESEGMENT_STATUSES)).order_by(Book.id)
    if book_id is not None:
        affected = affected.where(Book.id == book_id)
    books = stale = 0
    for affected_id in (await session.scalars(affected)).all():
        try:
            result = await resegment_book(session, storage, settings, affected_id)
        except ResegmentError as exc:
            log.warning("lexicon.resegment_skipped", book_id=str(affected_id), error=str(exc))
            continue
        books += 1
        stale += result.chapters_stale
    return LexiconUpdate(await list_entries(session, book_id), books, stale)
