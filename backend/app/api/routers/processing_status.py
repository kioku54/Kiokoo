"""``GET /processing`` and ``GET /processing/{book_id}``: the Processing screen (Part I §9.1).

The actions (``POST /processing/{book_id}/{action}``) live in their own router.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import DbSession
from app.api.errors import error_responses, not_found
from app.auth.deps import CurrentDevice
from app.core.config import Settings, get_settings
from app.processing.schemas import ProcessingDetail, ProcessingList
from app.processing.status import processing_detail, processing_list

router = APIRouter(prefix="/processing", tags=["processing"])


@router.get("", operation_id="processing_list", responses=error_responses(401))
async def list_processing(
    _: CurrentDevice,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProcessingList:
    """Unfinished books in processing order, with stage, progress and ETAs.

    Call it whenever the Processing screen opens and after every SSE (re)connect or
    ``resync`` event, then apply ``GET /events`` updates on top.
    """
    return await processing_list(session, settings)


@router.get("/{book_id}", operation_id="processing_get", responses=error_responses(401, 404))
async def get_processing(
    book_id: uuid.UUID,
    _: CurrentDevice,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProcessingDetail:
    """One book's card plus per-chapter status, progress and ETA (any book, even finished)."""
    detail = await processing_detail(session, settings, book_id)
    if detail is None:
        raise not_found("book not found")
    return detail
