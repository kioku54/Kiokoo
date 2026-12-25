"""``/voices``: list, create (presets in the MVP) and preview."""

import uuid

from fastapi import APIRouter, status

from app.api.deps import DbSession, SettingsDep, StorageDep
from app.api.errors import error_responses, not_found
from app.api.schemas.voices import VoiceCreate, VoiceOut, VoicePreviewRequested, VoicePreviewUrl
from app.auth.deps import CurrentDevice
from app.core.errors import NotImplementedFeatureError
from app.models import Voice
from app.voices import service

router = APIRouter(prefix="/voices", tags=["voices"])


def _voice_out(voice: Voice) -> VoiceOut:
    return VoiceOut(
        id=voice.id,
        name=voice.name,
        kind=voice.kind,
        engine=voice.engine,
        params=dict(voice.params),
        consent_confirmed=voice.consent_confirmed,
    )


@router.get("", operation_id="voices_list", responses=error_responses(401))
async def list_voices(_: CurrentDevice, session: DbSession) -> list[VoiceOut]:
    return [_voice_out(v) for v in await service.list_voices(session)]


@router.post(
    "",
    operation_id="voices_create",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 422, 501),
)
async def create_voice(
    body: VoiceCreate, _: CurrentDevice, session: DbSession, settings: SettingsDep
) -> VoiceOut:
    """Create a preset voice. ``kind=cloned`` returns 501 until voice cloning (Phase 3)."""
    if body.kind == "cloned":
        raise NotImplementedFeatureError("cloned voices are not available yet")
    voice = await service.create_preset(
        session, settings, name=body.name, engine=body.engine, params=body.params
    )
    return _voice_out(voice)


@router.post(
    "/{voice_id}/preview",
    operation_id="voices_preview",
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 404),
)
async def request_preview(
    voice_id: uuid.UUID, _: CurrentDevice, session: DbSession
) -> VoicePreviewRequested:
    """Render a sample sentence (highest priority). Poll ``voices_get_preview`` for the URL."""
    return VoicePreviewRequested(queued=await service.request_preview(session, voice_id))


@router.get(
    "/{voice_id}/preview",
    operation_id="voices_get_preview",
    responses=error_responses(401, 404),
)
async def get_preview(
    voice_id: uuid.UUID,
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
) -> VoicePreviewUrl:
    """Presigned URL (1 hour) of the voice's preview; 404 until it has been rendered."""
    preview = await service.preview_url(session, storage, settings, voice_id)
    if preview is None:
        raise not_found("no preview yet")
    return VoicePreviewUrl(url=preview.url, expires_at=preview.expires_at)
