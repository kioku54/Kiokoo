"""Response models of ``GET /processing`` and ``GET /processing/{book_id}`` (Part I §9.1)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models import BookStatus, ChapterAudioStatus


class EtaRangeOut(BaseModel):
    """p10-p90 range of ``eta_done`` from the last 50 measured chapters."""

    low: datetime
    high: datetime
    low_remaining_s: int = Field(description="Rounded like eta_remaining_s")
    high_remaining_s: int


class ProcessingBook(BaseModel):
    book_id: uuid.UUID
    title: str
    authors: list[str]
    status: BookStatus
    render_id: uuid.UUID | None = Field(description="Default render, once the book is confirmed")
    stage: int = Field(
        ge=1,
        le=7,
        description="1 upload, 2 metadata/parsing, 3 confirm (waiting for the user), "
        "4 read chapters, 5 render, 6 assemble, 7 done",
    )
    progress: float = Field(ge=0, le=1, description="Rendered characters / total characters")
    chapters_ready: int
    chapters_total: int
    can_listen_now: bool = Field(description="Chapter 1 is playable")
    queue_position: int | None = Field(description="1-based; null when not queued")
    eta_first_listen: datetime | None = Field(description="Chapter 1 playable; null if now/n.a.")
    eta_done: datetime | None
    eta_remaining_s: int | None = Field(description="eta_done - now, rounded (5 / 10 min)")
    eta_range: EtaRangeOut | None
    eta_rough: bool = Field(description="Fewer than 3 measured chapters: 'rough estimate'")
    paused: bool
    cancelled: bool
    waiting_for_gpu: bool = Field(description="Show 'waiting for a render machine', not an ETA")
    failed_reason: str | None
    failed_chapters: int
    render_error: str | None = Field(
        default=None,
        description="Why chapters failed to render: quota_exceeded (TTS credits used up), "
        "auth_failed (TTS API key missing/invalid), engine_unavailable, voice_unavailable, ... "
        "Retry the failed chapters once fixed.",
    )
    has_failed_segments: bool = Field(description="Some segments were replaced by silence")
    created_at: datetime


class ProcessingList(BaseModel):
    books: list[ProcessingBook] = Field(description="Unfinished books in processing order")
    waiting_for_gpu: bool
    waiting_since: datetime | None
    generated_at: datetime


class ProcessingChapter(BaseModel):
    chapter_id: uuid.UUID
    idx: int
    title: str
    status: ChapterAudioStatus | None = Field(description="null: no render yet")
    done_chars: int
    total_chars: int
    duration_ms: int | None
    eta: datetime | None = Field(description="When this chapter becomes playable")


class ProcessingDetail(ProcessingBook):
    chapters: list[ProcessingChapter]
    generated_at: datetime
