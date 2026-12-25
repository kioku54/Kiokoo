import uuid
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, Field

from app.models import SegmentKind

MIN_SPEED = 0.5
MAX_SPEED = 3.0
MAX_POSITION_MS = 2**31 - 1  # INTEGER columns (~24.8 days, far beyond any chapter)


class ProgressOut(BaseModel):
    render_id: uuid.UUID
    chapter_id: uuid.UUID
    position_ms: int
    speed: float
    finished: bool
    updated_at: datetime


class ProgressIn(BaseModel):
    render_id: uuid.UUID
    chapter_id: uuid.UUID
    position_ms: int = Field(
        ge=0, le=MAX_POSITION_MS, description="Position in the chapter's original audio time"
    )
    speed: float = Field(default=1.0, ge=MIN_SPEED, le=MAX_SPEED)
    finished: bool = False
    updated_at: AwareDatetime = Field(
        description="When the position was recorded on the device; the newer one wins. "
        "Values in the future are clamped to the server's clock."
    )


class ProgressPutResponse(BaseModel):
    applied: bool = Field(description="False when the server already had a newer position")
    progress: ProgressOut = Field(description="The server's current position (the winner)")


class BookmarkIn(BaseModel):
    id: uuid.UUID | None = Field(
        default=None,
        description="Client-generated id: re-sending the same id returns the stored bookmark",
    )
    chapter_id: uuid.UUID
    position_ms: int = Field(ge=0, le=MAX_POSITION_MS)
    note: str | None = Field(default=None, max_length=2000)


class BookmarkOut(BaseModel):
    id: uuid.UUID
    book_id: uuid.UUID
    chapter_id: uuid.UUID
    position_ms: int
    note: str | None
    created_at: datetime


class SegmentTextOut(BaseModel):
    idx: int = Field(description="Segment index, matches the sentence index in timings.json")
    para: int = Field(description="Paragraph index; -1 for the spoken intro")
    kind: SegmentKind
    text: str


class ChapterTextOut(BaseModel):
    chapter_id: uuid.UUID
    book_id: uuid.UUID
    idx: int
    title: str
    segments: list[SegmentTextOut]
