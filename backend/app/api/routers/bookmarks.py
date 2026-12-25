"""``/bookmarks``: add and delete by id, so devices never conflict (Part II §6)."""

import uuid

from fastapi import APIRouter, Depends, status

from app.api.deps import DbSession
from app.api.errors import ApiError, error_responses, not_found
from app.api.schemas.listening import BookmarkIn, BookmarkOut
from app.auth.deps import current_device
from app.listening import service

router = APIRouter(prefix="/bookmarks", tags=["bookmarks"], dependencies=[Depends(current_device)])


def _out(row: service.BookmarkRow) -> BookmarkOut:
    b = row.bookmark
    return BookmarkOut(
        id=b.id,
        book_id=row.book_id,
        chapter_id=b.chapter_id,
        position_ms=b.position_ms,
        note=b.note,
        created_at=b.created_at,
    )


@router.get("", operation_id="bookmarks_list", responses=error_responses(401))
async def list_bookmarks(session: DbSession, book_id: uuid.UUID | None = None) -> list[BookmarkOut]:
    """Bookmarks of one book (or all books), ordered by chapter then position."""
    return [_out(row) for row in await service.list_bookmarks(session, book_id)]


@router.post(
    "",
    operation_id="bookmarks_create",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 422),
)
async def create_bookmark(body: BookmarkIn, session: DbSession) -> BookmarkOut:
    """Create a bookmark. Idempotent: re-sending an existing ``id`` returns the stored one."""
    try:
        row = await service.create_bookmark(
            session,
            bookmark_id=body.id,
            chapter_id=body.chapter_id,
            position_ms=body.position_ms,
            note=body.note,
        )
    except service.InvalidReference as exc:
        raise ApiError(422, "invalid_reference", str(exc)) from None
    return _out(row)


@router.delete(
    "/{bookmark_id}",
    operation_id="bookmarks_delete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404),
)
async def delete_bookmark(bookmark_id: uuid.UUID, session: DbSession) -> None:
    if not await service.delete_bookmark(session, bookmark_id):
        raise not_found("bookmark not found")
