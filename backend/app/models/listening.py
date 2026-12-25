"""Listening position and bookmarks (architecture §5)."""

import uuid
from datetime import datetime

from sqlalchemy import REAL, ForeignKey, Index, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import UUID_PK_DEFAULT, Base


class PlaybackProgress(Base):
    __tablename__ = "playback_progress"

    book_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    render_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("renders.id"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chapters.id"))
    position_ms: Mapped[int]
    speed: Mapped[float] = mapped_column(REAL, server_default=text("1.0"))
    finished: Mapped[bool] = mapped_column(server_default=false())
    updated_at: Mapped[datetime]  # last-write-wins when syncing


class Bookmark(Base):
    __tablename__ = "bookmarks"
    __table_args__ = (Index(None, "chapter_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_PK_DEFAULT)
    chapter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chapters.id", ondelete="CASCADE"))
    position_ms: Mapped[int]
    note: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
