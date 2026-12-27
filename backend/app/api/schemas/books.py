import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.models import BookFormat, BookStatus, ChapterAudioStatus


class BookInitRequest(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$", description="sha256 of the file, hex")
    filename: str = Field(
        min_length=1,
        max_length=255,
        examples=["truyen-kieu.epub"],
        description="The extension (.epub, .pdf, .txt) gives the format",
    )
    size_bytes: int = Field(gt=0)
    content_type: str | None = Field(
        default=None,
        max_length=100,
        examples=["application/pdf"],
        description="MIME type, used only when the file name has no known extension",
    )


class UploadTarget(BaseModel):
    url: str
    method: Literal["PUT"] = "PUT"
    headers: dict[str, str] = Field(description="Send exactly these headers with the PUT")
    expires_at: datetime


class BookOut(BaseModel):
    id: uuid.UUID
    status: BookStatus
    format: BookFormat
    title: str
    authors: list[str]
    language: str
    cover_url: str | None = Field(description="Presigned GET, valid 1 hour")
    description: str | None
    publisher: str | None
    published_year: int | None
    isbn: str | None
    series: str | None
    series_index: float | None
    tags: list[str]
    spoken_title: str | None
    size_bytes: int | None
    metadata_extracted: dict[str, Any] | None = Field(description="Values read from the file")
    metadata_confirmed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class BookInitResponse(BaseModel):
    book: BookOut
    upload: UploadTarget | None = Field(
        description="null when the file is already on the server (duplicate sha256)"
    )


class RenderSummary(BaseModel):
    id: uuid.UUID
    chapters_total: int
    chapters_done: int


class ListeningProgress(BaseModel):
    chapter_id: uuid.UUID
    position_ms: int
    finished: bool
    updated_at: datetime


class LibraryBook(BaseModel):
    id: uuid.UUID
    title: str
    authors: list[str]
    cover_url: str | None
    status: BookStatus
    series: str | None
    series_index: float | None
    tags: list[str]
    created_at: datetime
    default_render: RenderSummary | None
    progress: ListeningProgress | None


class BookChapter(BaseModel):
    id: uuid.UUID
    idx: int
    title: str
    group_title: str | None
    char_count: int | None
    selected: bool = Field(
        description="Review-screen default: false for front/back matter (cover, title page, "
        "copyright/licence, colophon, table of contents, about-this-ebook pages)"
    )
    status: ChapterAudioStatus | None = Field(description="In the default render; null if none")
    duration_ms: int | None
    chapter_key: str | None


class BookRender(BaseModel):
    id: uuid.UUID
    voice_id: uuid.UUID
    voice_name: str
    is_default: bool
    paused: bool
    cancelled: bool


class BookDetail(BookOut):
    default_render_id: uuid.UUID | None
    chapters: list[BookChapter]
    renders: list[BookRender]
    tts_chars: int = Field(description="Characters a render of the whole book sends to TTS")
    estimated_tts_credits: dict[str, float] = Field(
        description="TTS provider credits a full render would cost, by voice engine "
        "(e.g. elevenlabs: 0.4 per character; 0 for self-hosted engines). Show the one of the "
        "chosen voice before confirming; already cached audio is not billed again."
    )


# One author or tag; the lists themselves are capped too (50 authors, 100 tags).
ListItem = Annotated[str, StringConstraints(max_length=500)]


class BookUpdate(BaseModel):
    """Only the fields present are changed; send null to clear an optional field."""

    title: str | None = Field(default=None, min_length=1, max_length=500)
    authors: list[ListItem] | None = Field(default=None, max_length=50)
    language: str | None = Field(default=None, min_length=2, max_length=35)
    series: str | None = Field(default=None, max_length=500)
    # Finite and within float4 (REAL) range: NaN/Infinity would otherwise be stored as-is.
    series_index: float | None = Field(default=None, allow_inf_nan=False, ge=0, le=1_000_000)
    description: str | None = Field(default=None, max_length=20_000)
    publisher: str | None = Field(default=None, max_length=500)
    published_year: int | None = Field(default=None, ge=0, le=9999)
    isbn: str | None = Field(default=None, max_length=32)
    tags: list[ListItem] | None = Field(default=None, max_length=100)
    spoken_title: str | None = Field(default=None, max_length=500)

    @field_validator("authors", "tags")
    @classmethod
    def _strip_items(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else [v.strip() for v in value if v.strip()]

    @model_validator(mode="after")
    def _required_not_null(self) -> "BookUpdate":
        for name in ("title", "authors", "language", "tags"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self

    def changes(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.model_fields_set}


class ResegmentOut(BaseModel):
    chapters_changed: int
    chapters_stale: int


class BookUpdateResponse(BaseModel):
    book: BookOut
    resegment: ResegmentOut | None = Field(
        description="Set when the edit changed the spoken text (language, title, authors)"
    )


class ConfirmRequest(BaseModel):
    voice_id: uuid.UUID


class ConfirmResponse(BaseModel):
    render_id: uuid.UUID


class ChapterPreviewOut(BaseModel):
    id: uuid.UUID
    idx: int
    title: str
    group_title: str | None
    char_count: int | None
    text: str = Field(description="First characters of the display text; paragraphs split by \\n")
    truncated: bool = Field(description="The chapter has more text than shown")


class BookPreviewOut(BaseModel):
    book_id: uuid.UUID
    format: BookFormat
    chapters: list[ChapterPreviewOut]


class IsbnSuggestion(BaseModel):
    """Metadata Open Library has for the ISBN. Never applied automatically: send the fields
    the user accepts to ``PATCH /books/{id}`` (same names and limits)."""

    isbn: str = Field(description="ISBN-13")
    title: str | None
    authors: list[str]
    publisher: str | None
    published_year: int | None
    language: str | None
    description: str | None
    series: str | None
    tags: list[str]
    cover_url: str | None = Field(description="Open Library cover image (download to apply)")
    source_url: str


class IsbnSuggestionsOut(BaseModel):
    isbn: str = Field(description="The ISBN looked up, normalised to ISBN-13")
    source: Literal["openlibrary"] = "openlibrary"
    suggestion: IsbnSuggestion | None = Field(description="null: Open Library does not know it")
