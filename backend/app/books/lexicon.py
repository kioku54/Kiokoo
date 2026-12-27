"""Pronunciation lexicon (table ``lexicon``): the effective lexicon of a book, and edits."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, delete, exists, func, insert, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Book, BookStatus, Chapter, Segment
from app.models import Lexicon as LexiconRow
from app.textnorm import Lexicon
from app.textnorm.unicode import fold_vietnamese_lookalikes, normalize_unicode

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
    books_queued: int  # books with a ``resegment_book`` job (new or already queued)


RESEGMENT_STATUSES = (BookStatus.REVIEW, BookStatus.READY)
# Above this many changed terms the text pre-filter is skipped (every book is queued).
MAX_PREFILTER_TERMS = 50


def changed_terms(old: Sequence[tuple[str, str]], new: Sequence[tuple[str, str]]) -> set[str]:
    """Terms added, removed or given a different spoken form."""
    before, after = dict(old), dict(new)
    return {t for t in before.keys() | after.keys() if before.get(t) != after.get(t)}


def _probe(term: str) -> str:
    """A piece of ``term`` that any text the term matches must contain.

    The longest whitespace-free run of the term, Unicode-cleaned and look-alike folded like
    the text the lexicon is applied to. A term may span a segment boundary (``TP. HCM``), so
    the whole term is not a safe probe, but each of its words is.
    """
    words = fold_vietnamese_lookalikes(normalize_unicode(term)).split()
    return max(words, key=len) if words else ""


def _mentions_any(terms: set[str]) -> ColumnElement[bool]:
    """Books with a segment whose display text may contain one of ``terms`` (a superset:
    case-insensitive, and per word of the term)."""
    text = func.translate(Segment.text_display, "\u00d0\u00f0", "\u0110\u0111")
    probes = sorted({p for p in map(_probe, terms) if p})
    return exists(
        select(Segment.id)
        .join(Chapter, Chapter.id == Segment.chapter_id)
        .where(
            Chapter.book_id == Book.id,
            or_(*(text.icontains(p, autoescape=True) for p in probes)),
        )
    )


async def replace_entries(
    session: AsyncSession,
    book_id: uuid.UUID | None,
    entries: Sequence[tuple[str, str]],
) -> LexiconUpdate:
    """Replace the entries of one scope and queue a resegment of the affected books (Part II §6).

    A book edit affects that book; a global edit affects every book in ``review`` or ``ready``
    (books still uploading or parsing pick up the lexicon when ``parse_book`` runs) whose text
    mentions a changed term. Nothing is queued when no term changed. The ``resegment_book``
    jobs commit together with the edit; each one marks the chapters whose ``chapter_key``
    changed ``stale`` with a low-priority job, so only those are re-rendered.
    """
    # Imported here: ``resegment`` itself depends on this module's ``load_lexicon``.
    from app.books.resegment import enqueue_resegment

    scope = LexiconRow.book_id.is_(None) if book_id is None else LexiconRow.book_id == book_id
    old = [(r.term, r.spoken) for r in await list_entries(session, book_id)]
    await session.execute(delete(LexiconRow).where(scope))
    if entries:
        await session.execute(
            insert(LexiconRow),
            [{"book_id": book_id, "term": t, "spoken": s} for t, s in entries],
        )

    terms = changed_terms(old, entries)
    if not terms:
        return LexiconUpdate(await list_entries(session, book_id), 0)
    affected = select(Book.id).where(Book.status.in_(RESEGMENT_STATUSES)).order_by(Book.id)
    if book_id is not None:
        affected = affected.where(Book.id == book_id)
    elif len(terms) <= MAX_PREFILTER_TERMS:
        affected = affected.where(_mentions_any(terms))
    books = 0
    for affected_id in (await session.scalars(affected)).all():
        await enqueue_resegment(session, affected_id)
        books += 1
    log.info("lexicon.resegment_queued", book_id=str(book_id) if book_id else None, books=books)
    return LexiconUpdate(await list_entries(session, book_id), books)
