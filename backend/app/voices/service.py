"""Voices: list, create (presets; cloned voices are Phase 3) and preview."""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.storage import Storage
from app.jobs import priority, queue
from app.models import Job, JobKind, Voice, VoiceKind
from app.render import service as renders
from app.tts import keys

DEFAULT_PRESET_NAME = "Giọng mặc định (fake)"


def preview_key(voice_id: uuid.UUID, voice_key: str) -> str:
    # TODO(M1.7): use app.render.plan.voice_preview_key once the dispatcher branch is merged.
    return f"voices/{voice_id}/preview-{voice_key[:8]}.wav"


def current_preview_key(settings: Settings, voice: Voice) -> str:
    """Preview object of the voice as spoken by the currently configured engine version."""
    version = renders.engine_version(settings, voice.engine)
    return preview_key(voice.id, keys.voice_key(voice.id, voice.engine, version, voice.params))


async def list_voices(session: AsyncSession) -> list[Voice]:
    return list((await session.scalars(select(Voice).order_by(Voice.name, Voice.id))).all())


async def create_preset(
    session: AsyncSession, settings: Settings, *, name: str, engine: str, params: dict[str, Any]
) -> Voice:
    renders.engine_version(settings, engine)
    voice = Voice(name=name, kind=VoiceKind.PRESET, engine=engine, params=params)
    session.add(voice)
    await session.flush()
    return voice


async def request_preview(session: AsyncSession, voice_id: uuid.UUID) -> bool:
    """Queue a ``voice_preview`` job unless one is already queued or running for this voice.
    Returns whether a job was created."""
    await renders.get_voice(session, voice_id)
    # enqueue_unique keys on (kind, render, chapter), which are all NULL here: lock per voice.
    lock_key = f"jobs.unique:{JobKind.VOICE_PREVIEW.value}:{voice_id}"
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0))))
    existing = await session.scalar(
        select(Job.id)
        .where(
            Job.kind == JobKind.VOICE_PREVIEW,
            Job.payload["voice_id"].astext == str(voice_id),
            Job.status.in_(queue.ACTIVE_STATUSES),
        )
        .limit(1)
    )
    if existing is not None:
        return False
    await queue.enqueue(
        session, JobKind.VOICE_PREVIEW, {"voice_id": str(voice_id)}, priority=priority.VOICE_PREVIEW
    )
    return True


@dataclass(frozen=True)
class PreviewUrl:
    url: str
    expires_at: datetime


async def preview_url(
    session: AsyncSession, storage: Storage, settings: Settings, voice_id: uuid.UUID
) -> PreviewUrl | None:
    """Presigned GET of the current preview, or None if it has not been rendered."""
    voice = await renders.get_voice(session, voice_id)
    key = current_preview_key(settings, voice)
    if not await asyncio.to_thread(storage.exists, key):
        return None
    ttl = settings.presign_ttl_s
    return PreviewUrl(storage.presign_get(key, ttl), datetime.now(UTC) + timedelta(seconds=ttl))


async def seed_default_voice(session: AsyncSession) -> Voice | None:
    """Dev helper: create the fake-engine preset if it does not exist. Returns it if created."""
    exists = await session.scalar(select(Voice.id).where(Voice.name == DEFAULT_PRESET_NAME))
    if exists is not None:
        return None
    voice = Voice(name=DEFAULT_PRESET_NAME, kind=VoiceKind.PRESET, engine="fake", params={})
    session.add(voice)
    await session.flush()
    return voice
