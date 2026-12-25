"""Books and content (architecture §5)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import REAL, BigInteger, ForeignKey, Index, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import UUID_PK_DEFAULT, Base, StrEnumText, enum_check
from app.models.enums import BookFormat, BookStatus, SegmentKind

EMPTY_TEXT_ARRAY = text("'{}'::text[]")


class Book(Base):
    __tablename__ = "books"
    __table_args__ = (
        enum_check("status", BookStatus),
        enum_check("format", BookFormat),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_PK_DEFAULT)
    status: Mapped[BookStatus] = mapped_column(StrEnumText(BookStatus))
    source_key: Mapped[str]  # books/{id}/source.epub
    source_sha: Mapped[str] = mapped_column(unique=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)  # declared at init, verified later
    format: Mapped[BookFormat] = mapped_column(StrEnumText(BookFormat))
    title: Mapped[str]
    authors: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=EMPTY_TEXT_ARRAY)
    language: Mapped[str] = mapped_column(server_default=text("'vi'"))
    cover_key: Mapped[str | None]
    description: Mapped[str | None]
    publisher: Mapped[str | None]
    published_year: Mapped[int | None]
    isbn: Mapped[str | None]
    series: Mapped[str | None]
    series_index: Mapped[float | None] = mapped_column(REAL)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=EMPTY_TEXT_ARRAY)
    spoken_title: Mapped[str | None]  # how to pronounce title and authors in the intro
    metadata_extracted: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # original values
    metadata_confirmed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Chapter(Base):
    __tablename__ = "chapters"
    __table_args__ = (UniqueConstraint("book_id", "idx"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_PK_DEFAULT)
    book_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    idx: Mapped[int]  # order in the book
    title: Mapped[str]
    group_title: Mapped[str | None]  # parent TOC entry, e.g. "Part I"
    source_href: Mapped[str | None]  # chapter location in the source file (EPUB nav/spine)
    char_count: Mapped[int | None]


class Segment(Base):
    __tablename__ = "segments"
    __table_args__ = (
        UniqueConstraint("chapter_id", "idx"),
        enum_check("kind", SegmentKind),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chapter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chapters.id", ondelete="CASCADE"))
    idx: Mapped[int]
    para_idx: Mapped[int]  # paragraph containing the sentence, used by read-along
    kind: Mapped[SegmentKind] = mapped_column(StrEnumText(SegmentKind))
    text_display: Mapped[str]
    text_tts: Mapped[str]
    text_hash: Mapped[str]  # hash(text_tts), used for segment_key
    pause_after_ms: Mapped[int]


class Lexicon(Base):
    """Abbreviation and pronunciation lexicon. ``book_id`` NULL = applies to all books."""

    __tablename__ = "lexicon"
    __table_args__ = (Index(None, "book_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    book_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    term: Mapped[str]
    spoken: Mapped[str]
