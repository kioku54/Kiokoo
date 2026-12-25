"""Effective pronunciation lexicon of a book (table ``lexicon``)."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Lexicon as LexiconRow
from app.textnorm import Lexicon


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
