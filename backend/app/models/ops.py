"""Operational tables added by the implementation plan: G5, G6, G7."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import REAL, BigInteger, ForeignKey, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class EtaSample(Base):
    """G5: predicted vs actual chapter render time, for the ETA p10-p90 range (SD§5)."""

    __tablename__ = "eta_samples"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    render_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("renders.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chapters.id", ondelete="CASCADE"))
    predicted_s: Mapped[float] = mapped_column(REAL)
    actual_s: Mapped[float] = mapped_column(REAL)
    at: Mapped[datetime] = mapped_column(server_default=func.now())


class Setting(Base):
    """G6: app-wide key/value settings (e.g. notification preferences)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class SegmentFailure(Base):
    """G7: segments replaced by silence after repeated failures; read by assemble and the UI."""

    __tablename__ = "segment_failures"

    render_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("renders.id", ondelete="CASCADE"), primary_key=True
    )
    segment_key: Mapped[str] = mapped_column(primary_key=True)
    chapter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chapters.id", ondelete="CASCADE"))
    error: Mapped[str | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    at: Mapped[datetime] = mapped_column(server_default=func.now())
