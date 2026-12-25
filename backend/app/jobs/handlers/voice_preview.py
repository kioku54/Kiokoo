"""``voice_preview`` (dispatcher role): render the fixed sample sentence for a voice (G10).

Payload ``{"voice_id"}``. The engine version comes from ``settings.tts_engine_versions`` (the VM
never loads engines); the endpoint PUTs the WAV straight to
``voices/{voice_id}/preview-{voice_key[:8]}.wav``. Idempotent: an existing preview is kept.
No event is emitted; the API polls for the object.
"""

import asyncio
import uuid

from app.core.db import session_scope
from app.core.logging import get_logger
from app.dispatch import dispatcher
from app.jobs import queue
from app.jobs.queue import PermanentJobError
from app.jobs.registry import JobContext, StopReason, register
from app.models import JobKind, Voice
from app.render.plan import voice_preview_key
from app.tts import keys
from app.tts.handler import WAV_CONTENT_TYPE
from app.tts.protocol import SynthItem, SynthRequest, VoiceSpec

log = get_logger(__name__)


@register(JobKind.VOICE_PREVIEW)
async def voice_preview(ctx: JobContext) -> None:
    try:
        voice_id = uuid.UUID(str(ctx.job.payload["voice_id"]))
    except (KeyError, ValueError) as exc:
        raise PermanentJobError("payload.voice_id must be a UUID") from exc
    async with ctx.sessionmaker() as s:
        voice = await s.get(Voice, voice_id)
    if voice is None:
        raise PermanentJobError(f"voice {voice_id} not found")
    version = ctx.settings.tts_engine_versions.get(voice.engine)
    if version is None:
        raise PermanentJobError(f"no engine version configured for {voice.engine!r}")

    vkey = keys.voice_key(voice.id, voice.engine, version, voice.params)
    object_key = voice_preview_key(voice.id, vkey)
    storage = ctx.storage
    if await asyncio.to_thread(storage.exists, object_key):
        return
    text = ctx.settings.voice_preview_text
    expires = dispatcher.presign_expiry_s(ctx.settings)

    def build() -> SynthRequest:
        ref_url = storage.presign_get(voice.ref_audio_key, expires) if voice.ref_audio_key else None
        return SynthRequest(
            engine=voice.engine,
            engine_version=version,
            voice=VoiceSpec(
                voice_key=vkey,
                params=dict(voice.params),
                ref_audio_url=ref_url,
                ref_transcript=voice.ref_transcript,
            ),
            items=[
                SynthItem(
                    segment_key=keys.segment_key(vkey, text),
                    text=text,
                    put_url=storage.presign_put(object_key, expires, content_type=WAV_CONTENT_TYPE),
                )
            ],
        )

    out = await dispatcher.call_endpoint(ctx, dispatcher.get_endpoint_client(ctx.settings), build)
    if isinstance(out, StopReason):
        if out is not StopReason.LEASE_LOST:
            await queue.requeue_if_running(ctx.sessionmaker, ctx.job)
        return
    async with session_scope(ctx.sessionmaker) as s:
        await dispatcher.record_endpoint_success(s, out)
    result = out.response.results[0]
    if not result.ok:
        raise RuntimeError(f"voice preview failed: {result.error}")
    log.info("voice_preview.done", voice_id=str(voice.id), key=object_key)
