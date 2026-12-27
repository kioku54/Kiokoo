"""``synth_chapter`` with the ElevenLabs engine in process (``RoutingClient``), the API mocked
with ``httpx.MockTransport``: real dispatcher, worker runtime, Postgres and MinIO.

Covers the paths that cost money or could hide a failure: a normal chapter, and the account
running out of credits half-way (the job fails visibly with ``quota_exceeded``, no segment
becomes silence, and the retry after topping up does not pay again for audio already made).
"""

import asyncio
import json
import threading

import httpx
import numpy as np
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.core.db import session_scope
from app.core.events import EventType
from app.core.storage import Storage
from app.dispatch.client import InProcessClient, RoutingClient
from app.dispatch.dispatcher import override_endpoint_client
from app.jobs import priority
from app.models import JobStatus, SegmentFailure
from app.processing.status import processing_detail
from app.render import service as renders
from app.render.plan import load_chapter_plan
from app.tts.elevenlabs import ElevenLabsEngine
from app.tts.handler import SynthHandler
from app.tts.protocol import QUOTA_EXCEEDED
from app.voices.service import ELEVENLABS_PRESET_PARAMS
from tests.factories import make_book
from tests.integration.dispatch.test_dispatcher import (
    SM,
    _settings,
    capture_events,
    enqueue_synth,
    run_next,
)
from tests.integration.jobs.helpers import chapter_status

pytestmark = pytest.mark.integration


class QuotaApi:
    """Mock ElevenLabs that bills ``budget`` successful requests, then answers 401
    ``quota_exceeded`` (like the real API once the credits are gone)."""

    def __init__(self, budget: int | None = None) -> None:
        self.budget = budget
        self.billed: list[str] = []
        self.requests = 0
        self._lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        text = json.loads(request.content)["text"]
        with self._lock:
            self.requests += 1
            if self.budget is not None and len(self.billed) >= self.budget:
                return httpx.Response(
                    401, json={"detail": {"status": "quota_exceeded", "message": "no credits"}}
                )
            self.billed.append(text)
        n = round(len(text) * 0.066 * 24_000)
        pcm = ((np.arange(n) % 2000 - 1000) * 8).astype("<i2")
        return httpx.Response(
            200, content=pcm.tobytes(), headers={"character-cost": str(len(text))}
        )


def routing_client(api: QuotaApi) -> RoutingClient:
    engine = ElevenLabsEngine(
        SecretStr("sk_test"),
        base_url="https://el.test",
        max_concurrency=1,  # deterministic: the quota error stops the batch where it happens
        transport=httpx.MockTransport(api),
        sleep=lambda _: None,
    )
    engine.load("cpu")

    def no_gpu_endpoint() -> InProcessClient:
        raise AssertionError("ElevenLabs must not go to the GPU endpoint")

    return RoutingClient(["elevenlabs"], InProcessClient(SynthHandler(engine)), no_gpu_endpoint)


async def make_el_book(sm: SM):
    return await make_book(sm, engine="elevenlabs", voice_params=dict(ELEVENLABS_PRESET_PARAMS))


async def test_chapter_is_rendered_by_elevenlabs_in_process(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    refs = await make_el_book(sm)
    assert refs.render_id is not None
    await enqueue_synth(sm, refs)
    api = QuotaApi()

    with override_endpoint_client(routing_client(api)):
        job = await run_next(sm, minio_storage, _settings(tts_batch_size=8))

    assert job.status is JobStatus.DONE
    assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) == "assembling"
    async with sm() as s:
        plan = await load_chapter_plan(s, refs.render_id, refs.chapter_ids[0])
    texts = [seg.text_tts for seg in plan.segments if seg.chars]
    assert sorted(api.billed) == sorted(texts)  # one paid request per segment
    for seg in plan.segments:
        assert minio_storage.exists(seg.cache_key)


async def test_quota_exceeded_fails_the_render_visibly_and_retry_does_not_rebill(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
):
    sm = db_sessionmaker
    refs = await make_el_book(sm)
    assert refs.render_id is not None
    await enqueue_synth(sm, refs)
    api = QuotaApi(budget=1)
    client = routing_client(api)
    settings = _settings(tts_batch_size=8)

    async with capture_events(migrated_db_url) as events:
        with override_endpoint_client(client):
            job = await run_next(sm, minio_storage, settings)
        await asyncio.sleep(0.3)  # the hook's NOTIFY reaches the listener

    # The job fails at once (no retries, no silence) and says why.
    assert job.status is JobStatus.FAILED and job.attempts == 1
    assert (job.last_error or "").startswith(f"PermanentJobError: {QUOTA_EXCEEDED}:")
    assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) == "failed"
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(SegmentFailure)) == 0
    failed = [e.data for e in events if e.type is EventType.RENDER_FAILED]
    assert failed == [
        {
            "book_id": str(refs.book_id),
            "render_id": str(refs.render_id),
            "chapter_id": str(refs.chapter_ids[0]),
            "code": QUOTA_EXCEEDED,
            "reason": failed[0]["reason"],
        }
    ]
    async with sm() as s:
        detail = await processing_detail(s, settings, refs.book_id)
    assert detail is not None
    assert detail.render_error == QUOTA_EXCEEDED and detail.failed_chapters == 1
    assert not detail.has_failed_segments
    assert api.requests == 2 and len(api.billed) == 1  # the 3rd text was never sent

    # The user tops up and retries the failed chapters.
    api.budget = None
    async with session_scope(sm) as s:
        await renders.requeue_chapters(s, refs.render_id, priority.new_render_chapter)
    with override_endpoint_client(client):
        job = await run_next(sm, minio_storage, settings)

    assert job.status is JobStatus.DONE
    assert await chapter_status(sm, refs.render_id, refs.chapter_ids[0]) == "assembling"
    async with sm() as s:
        plan = await load_chapter_plan(s, refs.render_id, refs.chapter_ids[0])
    texts = [seg.text_tts for seg in plan.segments if seg.chars]
    # Every text billed exactly once: the one rendered before the quota error came from the
    # engine's cache on the retry.
    assert sorted(api.billed) == sorted(texts)
    async with sm() as s:
        detail = await processing_detail(s, settings, refs.book_id)
    assert detail is not None and detail.render_error is None
