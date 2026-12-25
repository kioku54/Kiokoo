"""``/processing``: actions of the Processing screen (architecture §9.1, G9).

``GET /processing`` and ``GET /processing/{book_id}`` belong to M1.10 (with SSE and ETA).
"""

import uuid

from fastapi import APIRouter

from app.api.deps import DbSession, StorageDep
from app.api.errors import error_responses
from app.api.schemas.processing import ProcessingActionResult
from app.auth.deps import CurrentDevice
from app.books import service
from app.books.service import ProcessingAction

router = APIRouter(prefix="/processing", tags=["processing"])


@router.post(
    "/{book_id}/{action}",
    operation_id="processing_action",
    responses=error_responses(401, 404, 409),
)
async def processing_action(
    book_id: uuid.UUID,
    action: ProcessingAction,
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
) -> ProcessingActionResult:
    """``pause`` / ``resume`` every render of the book; ``cancel`` its renders (a book not
    confirmed yet is deleted instead); ``retry`` a failed book (parse again) or the failed
    chapters of its renders; ``prioritize`` the book's remaining chapters."""
    result = await service.processing_action(session, storage, book_id, action)
    return ProcessingActionResult(
        action=result.action,
        book_status=result.book_status,
        book_deleted=result.book_deleted,
        renders_changed=result.renders_changed,
        jobs_changed=result.jobs_changed,
    )
