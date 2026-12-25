"""``synth_chapter`` edge paths: bad payloads, vanished rows, re-runs of finished or failed
chapters, and cloned voices (reference audio presigned for the endpoint)."""

import asyncio
import uuid

import pytest
from sqlalchemy import delete, update

from app.core.db import session_scope
from app.core.storage import Storage
from app.dispatch.dispatcher import find_missing, override_endpoint_client
from app.models import ChapterAudio, ChapterAudioStatus, JobKind, JobStatus, Voice
from tests.factories import make_book
from tests.integration.jobs.helpers import add_job

from .test_dispatcher import (
    SM,
    SpyClient,
    _settings,
    chapter_row,
    enqueue_synth,
    jobs_of,
    load_plan,
    run_next,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "payload",
    [{}, {"render_id": "x", "chapter_id": str(uuid.uuid4())}, {"render_id": str(uuid.uuid4())}],
)
async def test_bad_payload_fails_permanently(
    db_sessionmaker: SM, minio_storage: Storage, payload: dict[str, str]
):
    sm = db_sessionmaker
    await add_job(sm, JobKind.SYNTH_CHAPTER, payload=payload)
    spy = SpyClient()
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())
    assert job.status is JobStatus.FAILED and job.attempts == 1
    assert job.last_error and "must be a UUID" in job.last_error
    assert spy.requests == []


async def test_unknown_render_or_chapter_fails_permanently(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    payload = {"render_id": str(uuid.uuid4()), "chapter_id": str(uuid.uuid4())}
    await add_job(sm, JobKind.SYNTH_CHAPTER, payload=payload)
    with override_endpoint_client(SpyClient()):
        job = await run_next(sm, minio_storage, _settings())
    assert job.status is JobStatus.FAILED and job.attempts == 1


async def test_missing_chapter_audio_row_fails_permanently(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    refs = await make_book(sm)
    async with session_scope(sm) as s:
        await s.execute(delete(ChapterAudio).where(ChapterAudio.render_id == refs.render_id))
    await enqueue_synth(sm, refs)
    spy = SpyClient()
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())
    assert job.status is JobStatus.FAILED and job.attempts == 1
    assert spy.requests == []


@pytest.mark.parametrize("status", [ChapterAudioStatus.ASSEMBLING, ChapterAudioStatus.DONE])
async def test_already_synthesized_chapter_is_a_no_op(
    db_sessionmaker: SM, minio_storage: Storage, status: ChapterAudioStatus
):
    sm = db_sessionmaker
    refs = await make_book(sm, chapter_status=status)
    await enqueue_synth(sm, refs)
    spy = SpyClient()
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())
    assert job.status is JobStatus.DONE
    assert spy.requests == []
    assert (await chapter_row(sm, refs)).status is status
    assert await jobs_of(sm, JobKind.ASSEMBLE_CHAPTER) == []


async def test_failed_chapter_rerun_by_hand_is_rendered_again(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    refs = await make_book(sm, chapter_status=ChapterAudioStatus.FAILED)
    await enqueue_synth(sm, refs)
    spy = SpyClient()
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())
    assert job.status is JobStatus.DONE
    assert spy.requests
    assert (await chapter_row(sm, refs)).status is ChapterAudioStatus.ASSEMBLING
    assert len(await jobs_of(sm, JobKind.ASSEMBLE_CHAPTER)) == 1


async def test_cloned_voice_sends_a_presigned_reference(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    refs = await make_book(sm)
    ref_key = f"voices/{refs.voice_id}/ref.wav"
    await asyncio.to_thread(minio_storage.put_bytes, ref_key, b"RIFF....", "audio/wav")
    async with session_scope(sm) as s:
        await s.execute(
            update(Voice)
            .where(Voice.id == refs.voice_id)
            .values(ref_audio_key=ref_key, ref_transcript="Xin chào")
        )
    await enqueue_synth(sm, refs)
    spy = SpyClient()
    with override_endpoint_client(spy):
        job = await run_next(sm, minio_storage, _settings())
    assert job.status is JobStatus.DONE, job.last_error
    voice = spy.requests[0].voice
    assert voice.ref_transcript == "Xin chào"
    assert voice.ref_audio_url and ref_key in voice.ref_audio_url


async def test_find_missing(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    refs = await make_book(sm)
    plan = await load_plan(sm, refs)
    assert await find_missing(minio_storage, [], 4) == []
    segs = list(plan.segments)
    await asyncio.to_thread(minio_storage.put_bytes, segs[1].cache_key, b"x", "audio/wav")
    missing = await find_missing(minio_storage, segs, 2)
    assert [s.segment_key for s in missing] == [s.segment_key for i, s in enumerate(segs) if i != 1]
