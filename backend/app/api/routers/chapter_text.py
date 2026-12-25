"""``/chapters/{id}/text``: chapter text by segment, for read-along (architecture §9.3)."""

import uuid

from fastapi import APIRouter, Depends

from app.api.deps import DbSession
from app.api.errors import error_responses, not_found
from app.api.schemas.listening import ChapterTextOut, SegmentTextOut
from app.auth.deps import current_device
from app.listening import service

router = APIRouter(prefix="/chapters", tags=["chapters"], dependencies=[Depends(current_device)])


@router.get(
    "/{chapter_id}/text",
    operation_id="chapters_text",
    responses=error_responses(401, 404),
)
async def chapter_text(chapter_id: uuid.UUID, session: DbSession) -> ChapterTextOut:
    """Display text of every sentence, with its paragraph index (``-1``: spoken intro)."""
    found = await service.chapter_text(session, chapter_id)
    if found is None:
        raise not_found("chapter not found")
    chapter = found.chapter
    return ChapterTextOut(
        chapter_id=chapter.id,
        book_id=chapter.book_id,
        idx=chapter.idx,
        title=chapter.title,
        segments=[
            SegmentTextOut(idx=s.idx, para=s.para_idx, kind=s.kind, text=s.text_display)
            for s in found.segments
        ],
    )
