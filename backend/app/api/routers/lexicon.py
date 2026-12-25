"""``/lexicon``: pronunciation lexicon, global or per book (Part II §6)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import DbSession
from app.api.errors import error_responses, not_found
from app.api.schemas.lexicon import LexiconEntry, LexiconOut, LexiconPut, LexiconPutResponse
from app.auth.deps import current_device
from app.books import lexicon
from app.core.config import Settings, get_settings
from app.core.storage import Storage, get_storage
from app.listening.service import book_exists
from app.models import Lexicon as LexiconRow

router = APIRouter(prefix="/lexicon", tags=["lexicon"], dependencies=[Depends(current_device)])

SettingsDep = Annotated[Settings, Depends(get_settings)]
StorageDep = Annotated[Storage, Depends(get_storage)]


def _entries(rows: list[LexiconRow]) -> list[LexiconEntry]:
    return [LexiconEntry(term=r.term, spoken=r.spoken) for r in rows]


@router.get("", operation_id="lexicon_get", responses=error_responses(401, 404))
async def get_lexicon(session: DbSession, book_id: uuid.UUID | None = None) -> LexiconOut:
    """The book's own entries, or the global entries without ``book_id``."""
    if book_id is not None and not await book_exists(session, book_id):
        raise not_found("book not found")
    return LexiconOut(
        book_id=book_id, entries=_entries(await lexicon.list_entries(session, book_id))
    )


@router.put("", operation_id="lexicon_put", responses=error_responses(401, 404, 422))
async def put_lexicon(
    body: LexiconPut, session: DbSession, storage: StorageDep, settings: SettingsDep
) -> LexiconPutResponse:
    """Replace the entries of one scope (a book, or global when ``book_id`` is null).

    The affected books are resegmented in the same request: rendered chapters whose text
    changed become ``stale`` and are re-rendered at low priority. A global edit touches every
    book in review or ready, so it can take a few seconds on a large library.
    """
    if body.book_id is not None and not await book_exists(session, body.book_id):
        raise not_found("book not found")
    result = await lexicon.replace_entries(
        session, storage, settings, body.book_id, [(e.term, e.spoken) for e in body.entries]
    )
    return LexiconPutResponse(
        book_id=body.book_id,
        entries=_entries(result.entries),
        books_resegmented=result.books_resegmented,
        chapters_stale=result.chapters_stale,
    )
