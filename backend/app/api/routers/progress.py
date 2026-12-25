"""``/books/{id}/progress``: listening position sync, last-write-wins (architecture §9.2)."""

import uuid

from fastapi import APIRouter, Depends

from app.api.deps import DbSession
from app.api.errors import ApiError, error_responses, not_found
from app.api.schemas.listening import ProgressIn, ProgressOut, ProgressPutResponse
from app.auth.deps import current_device
from app.listening import service
from app.models import PlaybackProgress

router = APIRouter(tags=["progress"], dependencies=[Depends(current_device)])


def _out(row: PlaybackProgress) -> ProgressOut:
    return ProgressOut(
        render_id=row.render_id,
        chapter_id=row.chapter_id,
        position_ms=row.position_ms,
        speed=row.speed,
        finished=row.finished,
        updated_at=row.updated_at,
    )


@router.get(
    "/books/{book_id}/progress",
    operation_id="progress_get",
    responses=error_responses(401, 404),
)
async def get_progress(book_id: uuid.UUID, session: DbSession) -> ProgressOut:
    """The saved listening position. 404 when the book is unknown or has no position yet."""
    row = await service.get_progress(session, book_id)
    if row is None:
        raise not_found("no listening position for this book")
    return _out(row)


@router.put(
    "/books/{book_id}/progress",
    operation_id="progress_put",
    responses=error_responses(401, 404, 422),
)
async def put_progress(
    book_id: uuid.UUID, body: ProgressIn, session: DbSession
) -> ProgressPutResponse:
    """Save the position if ``updated_at`` is newer than the server's (last-write-wins).

    The response always carries the server's current position: when ``applied`` is false the
    client should adopt it. Also promotes rendering of the next chapters (lookahead).
    """
    if not await service.book_exists(session, book_id):
        raise not_found("book not found")
    try:
        result = await service.put_progress(
            session,
            book_id,
            render_id=body.render_id,
            chapter_id=body.chapter_id,
            position_ms=body.position_ms,
            speed=body.speed,
            finished=body.finished,
            updated_at=body.updated_at,
        )
    except service.InvalidReference as exc:
        raise ApiError(422, "invalid_reference", str(exc)) from None
    return ProgressPutResponse(applied=result.applied, progress=_out(result.progress))
