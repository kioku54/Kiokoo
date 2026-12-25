import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models import ChapterAudioStatus


class RenderCreate(BaseModel):
    voice_id: uuid.UUID
    make_default: bool = False


class RenderCreated(BaseModel):
    render_id: uuid.UUID


class RenderChapter(BaseModel):
    chapter_id: uuid.UUID
    idx: int
    title: str
    status: ChapterAudioStatus
    done_chars: int
    total_chars: int | None
    duration_ms: int | None
    chapter_key: str | None


class RenderOut(BaseModel):
    id: uuid.UUID
    book_id: uuid.UUID
    voice_id: uuid.UUID
    voice_name: str
    engine: str
    engine_version: str
    is_default: bool
    paused: bool
    cancelled: bool
    created_at: datetime
    chapters: list[RenderChapter]


class RenderUpdate(BaseModel):
    is_default: bool


class ChapterAudioUrls(BaseModel):
    audio_url: str = Field(description="Presigned GET of the .m4a (HTTP Range supported)")
    timings_url: str = Field(description="Presigned GET of the .timings.json")
    chapter_key: str
    duration_ms: int | None
    expires_at: datetime


class ChapterPrioritized(BaseModel):
    status: ChapterAudioStatus
    jobs_reprioritized: int
    job_enqueued: bool
