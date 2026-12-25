"""Renders (one book x one voice): create, status, audio URLs, prioritize, default."""

import uuid

from fastapi import APIRouter, status

from app.api.deps import DbSession, SettingsDep, StorageDep
from app.api.errors import error_responses
from app.api.schemas.renders import (
    ChapterAudioUrls,
    ChapterPrioritized,
    RenderChapter,
    RenderCreate,
    RenderCreated,
    RenderOut,
    RenderUpdate,
)
from app.auth.deps import CurrentDevice
from app.render import service

router = APIRouter(tags=["renders"])


@router.post(
    "/books/{book_id}/renders",
    operation_id="renders_create",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 404, 409, 422),
)
async def create_render(
    book_id: uuid.UUID,
    body: RenderCreate,
    _: CurrentDevice,
    session: DbSession,
    settings: SettingsDep,
) -> RenderCreated:
    """Render a ``ready`` book with another voice (background priority). 409
    ``render_exists`` if the book already has an active render with this voice; a cancelled
    one is resumed."""
    render = await service.add_render(
        session, settings, book_id=book_id, voice_id=body.voice_id, make_default=body.make_default
    )
    return RenderCreated(render_id=render.id)


async def _render_out(session: DbSession, render_id: uuid.UUID) -> RenderOut:
    render = await service.get_render(session, render_id)
    voice = await service.get_voice(session, render.voice_id)
    chapters = await service.render_chapters(session, render_id)
    return RenderOut(
        id=render.id,
        book_id=render.book_id,
        voice_id=render.voice_id,
        voice_name=voice.name,
        engine=render.engine,
        engine_version=render.engine_version,
        is_default=render.is_default,
        paused=render.paused,
        cancelled=render.cancelled_at is not None,
        created_at=render.created_at,
        chapters=[
            RenderChapter(
                chapter_id=c.chapter.id,
                idx=c.chapter.idx,
                title=c.chapter.title,
                status=c.audio.status,
                done_chars=c.audio.done_chars,
                total_chars=c.audio.total_chars,
                duration_ms=c.audio.duration_ms,
                chapter_key=c.audio.chapter_key,
            )
            for c in chapters
        ],
    )


@router.get("/renders/{render_id}", operation_id="renders_get", responses=error_responses(401, 404))
async def get_render(render_id: uuid.UUID, _: CurrentDevice, session: DbSession) -> RenderOut:
    """Per-chapter status and progress (characters) of a render."""
    return await _render_out(session, render_id)


@router.patch(
    "/renders/{render_id}",
    operation_id="renders_update",
    responses=error_responses(401, 404, 409),
)
async def update_render(
    render_id: uuid.UUID, body: RenderUpdate, _: CurrentDevice, session: DbSession
) -> RenderOut:
    """Make this render the book's default (the previous default is unset), or unset it."""
    await service.set_default(session, render_id, body.is_default)
    return await _render_out(session, render_id)


@router.get(
    "/renders/{render_id}/chapters/{chapter_id}/audio",
    operation_id="renders_chapter_audio",
    responses=error_responses(401, 404, 409),
)
async def chapter_audio(
    render_id: uuid.UUID,
    chapter_id: uuid.UUID,
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
) -> ChapterAudioUrls:
    """Presigned URLs (1 hour) for a finished chapter; 409 ``not_ready`` otherwise. Request
    new URLs when they expire; ``chapter_key`` changes when the chapter is re-rendered."""
    urls = await service.audio_urls(session, storage, settings, render_id, chapter_id)
    return ChapterAudioUrls(
        audio_url=urls.audio_url,
        timings_url=urls.timings_url,
        chapter_key=urls.chapter_key,
        duration_ms=urls.duration_ms,
        expires_at=urls.expires_at,
    )


@router.post(
    "/renders/{render_id}/chapters/{chapter_id}/prioritize",
    operation_id="renders_prioritize_chapter",
    responses=error_responses(401, 404, 409),
)
async def prioritize_chapter(
    render_id: uuid.UUID, chapter_id: uuid.UUID, _: CurrentDevice, session: DbSession
) -> ChapterPrioritized:
    """The user opened a chapter without audio: render it next."""
    result = await service.prioritize_chapter(session, render_id, chapter_id)
    return ChapterPrioritized(
        status=result.status,
        jobs_reprioritized=result.jobs_reprioritized,
        job_enqueued=result.job_enqueued,
    )
