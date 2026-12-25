"""Postgres job queue (architecture §7)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Index, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, StrEnumText, enum_check
from app.models.enums import JobKind, JobStatus


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        enum_check("kind", JobKind),
        enum_check("status", JobStatus),
        # Claim order: lowest priority first, then FIFO; only queued rows are indexed.
        Index(
            "ix_jobs_queued_priority_created_at",
            "priority",
            "created_at",
            postgresql_where=text(f"status = '{JobStatus.QUEUED.value}'"),
        ),
        Index(None, "status", "heartbeat_at"),  # reaper
        Index(None, "render_id"),
        Index(None, "chapter_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[JobKind] = mapped_column(StrEnumText(JobKind))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # NULL for jobs not tied to a render.
    render_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("renders.id", ondelete="CASCADE")
    )
    # G1: chapter the job works on (dispatcher, prioritize, per-chapter ETA).
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE")
    )
    priority: Mapped[int] = mapped_column(server_default=text("100"))  # lower runs first
    status: Mapped[JobStatus] = mapped_column(
        StrEnumText(JobStatus), server_default=JobStatus.QUEUED.value
    )
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    last_error: Mapped[str | None]
    run_after: Mapped[datetime] = mapped_column(server_default=func.now())
    locked_at: Mapped[datetime | None]
    heartbeat_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
