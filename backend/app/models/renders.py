"""Renders (one book x one voice), per-chapter audio and engine speed stats (architecture §5)."""

import uuid
from datetime import datetime

from sqlalchemy import REAL, ForeignKey, Index, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import UUID_PK_DEFAULT, Base, StrEnumText, enum_check
from app.models.enums import ChapterAudioStatus


class Render(Base):
    __tablename__ = "renders"
    __table_args__ = (
        # At most one default render per book.
        Index(
            "uq_renders_book_id_is_default",
            "book_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_PK_DEFAULT)
    book_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    voice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("voices.id"))
    engine: Mapped[str]
    engine_version: Mapped[str]
    is_default: Mapped[bool] = mapped_column(server_default=false())
    paused: Mapped[bool] = mapped_column(server_default=false())  # Processing screen
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # G9: cancel from the Processing screen; queued jobs of a cancelled render are not claimed.
    cancelled_at: Mapped[datetime | None]


class ChapterAudio(Base):
    __tablename__ = "chapter_audio"
    __table_args__ = (
        enum_check("status", ChapterAudioStatus),
        Index(None, "render_id", "status"),
    )

    render_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("renders.id", ondelete="CASCADE"), primary_key=True
    )
    chapter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[ChapterAudioStatus] = mapped_column(StrEnumText(ChapterAudioStatus))
    done_chars: Mapped[int] = mapped_column(server_default=text("0"))  # progress in chars
    total_chars: Mapped[int | None]
    audio_key: Mapped[str | None]
    timings_key: Mapped[str | None]
    duration_ms: Mapped[int | None]
    chapter_key: Mapped[str | None]  # content hash, see Part II §6
    # G5 (ETA accuracy): set when synthesis of this chapter is first claimed, cleared when the
    # chapter is done and the predicted-vs-actual sample has been recorded in eta_samples.
    synth_started_at: Mapped[datetime | None]
    eta_predicted_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class EngineStats(Base):
    """Measured synthesis speed per (engine, voice_key), used for ETA."""

    __tablename__ = "engine_stats"

    engine: Mapped[str] = mapped_column(primary_key=True)
    voice_key: Mapped[str] = mapped_column(primary_key=True)
    chars_per_sec: Mapped[float] = mapped_column(REAL)  # EWMA
    samples: Mapped[int] = mapped_column(server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
