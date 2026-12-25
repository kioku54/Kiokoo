"""Shared helpers for the Processing / SSE tests: settings, auth headers, queue setup."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.auth import tokens
from app.core.config import Settings, get_settings
from app.core.db import session_scope
from app.jobs import queue
from app.main import create_app
from app.models import ChapterAudio, Device, Job, JobKind, JobStatus, User

SM = async_sessionmaker[AsyncSession]
JWT_SECRET = "test-jwt-secret-at-least-32-bytes-long"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "jwt_secret": JWT_SECRET,
        "eta_default_chars_per_sec": 100.0,
        "eta_cold_start_s": 0.0,
        "eta_event_min_interval_s": 0.0,
        "sse_heartbeat_s": 15.0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def make_app(sm: SM, settings: Settings) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: sm
    app.dependency_overrides[get_settings] = lambda: settings
    return app


async def auth_headers(sm: SM) -> dict[str, str]:
    """A user and a device created directly, plus a valid access token for them."""
    async with session_scope(sm) as s:
        user = User(username=f"u{uuid.uuid4().hex[:8]}", password_hash="x")
        s.add(user)
        await s.flush()
        device = Device(
            user_id=user.id,
            name="test",
            refresh_hash="x",
            refresh_expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        s.add(device)
        await s.flush()
        user_id, device_id = user.id, device.id
    token = tokens.create_access_token(
        user_id=user_id, device_id=device_id, secret=JWT_SECRET, ttl=timedelta(minutes=15)
    )
    return {"Authorization": f"Bearer {token}"}


async def set_chapter(sm: SM, render_id: uuid.UUID, chapter_id: uuid.UUID, **values: Any) -> None:
    async with session_scope(sm) as s:
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id)
            .values(**values)
        )


async def add_synth_job(
    sm: SM,
    render_id: uuid.UUID,
    chapter_id: uuid.UUID,
    *,
    priority: int = 100,
    running: bool = False,
    kind: JobKind = JobKind.SYNTH_CHAPTER,
) -> int:
    async with session_scope(sm) as s:
        job = await queue.enqueue(
            s,
            kind,
            {"render_id": str(render_id), "chapter_id": str(chapter_id)},
            priority=priority,
            render_id=render_id,
            chapter_id=chapter_id,
        )
        if running:
            await s.execute(
                update(Job)
                .where(Job.id == job.id)
                .values(status=JobStatus.RUNNING, locked_at=datetime.now(UTC))
            )
        return job.id
