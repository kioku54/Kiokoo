"""``assemble_chapter`` (and the ``send_push`` job it enqueues) against Postgres + MinIO."""

import asyncio
import contextlib
import io
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
import soundfile as sf
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audio import AudioError
from app.core.config import Settings
from app.core.db import session_scope
from app.core.events import Event, EventType, listen
from app.core.storage import Storage
from app.jobs import priority, queue
from app.jobs.handlers import assemble_chapter as assemble_mod
from app.jobs.handlers.send_push import send_push
from app.jobs.registry import JobContext, load_handlers
from app.models import (
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
    Segment,
    SegmentFailure,
    Setting,
)
from app.render.plan import ChapterPlan, load_chapter_plan
from app.render.speed import ASSEMBLE_SPEED_KEY, get_assemble_speed
from app.tts.base import VoiceState
from app.tts.fake import FakeEngine
from tests.factories import make_book

from .helpers import add_job, get_job

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]
C = ChapterAudioStatus
SR = 24_000
CHAPTERS = (
    ("Chương một", "Buổi sáng hôm ấy trời trong và lạnh.", "Anh bước ra khỏi nhà."),
    ("Chương hai", "Con đường làng còn ướt sương.", "Tiếng gà gáy xa xa."),
)


# ---- helpers ----------------------------------------------------------------------------------


async def _plan(sm: SM, render_id: uuid.UUID, chapter_id: uuid.UUID) -> ChapterPlan:
    async with sm() as s:
        return await load_chapter_plan(s, render_id, chapter_id)


def _write_wavs(storage: Storage, plan: ChapterPlan, skip: Sequence[int] = ()) -> None:
    engine = FakeEngine(sample_rate=SR)
    voice = VoiceState(voice_key=plan.voice_key, params=plan.voice_params)
    for seg in plan.segments:
        if seg.idx in skip:
            continue
        (pcm,) = engine.synthesize([seg.text_tts], voice)
        buf = io.BytesIO()
        sf.write(buf, pcm, SR, format="WAV", subtype="PCM_16")
        storage.put_bytes(seg.cache_key, buf.getvalue(), "audio/wav")


async def _setup(
    sm: SM, storage: Storage, *, chapter: int = 0, skip: Sequence[int] = ()
) -> tuple[Any, ChapterPlan]:
    refs = await make_book(sm, chapters=CHAPTERS, chapter_status=C.ASSEMBLING)
    assert refs.render_id is not None
    plan = await _plan(sm, refs.render_id, refs.chapter_ids[chapter])
    _write_wavs(storage, plan, skip)
    return refs, plan


async def _run(sm: SM, storage: Storage, plan: ChapterPlan, *, prio: int = 7) -> int:
    """Enqueue, claim and run one assemble job directly; return its id."""
    job_id = await add_job(
        sm,
        JobKind.ASSEMBLE_CHAPTER,
        priority=prio,
        payload={"render_id": str(plan.render_id), "chapter_id": str(plan.chapter_id)},
        render_id=plan.render_id,
        chapter_id=plan.chapter_id,
    )
    job = await queue.claim(sm, [JobKind.ASSEMBLE_CHAPTER], "test")
    assert job is not None and job.id == job_id
    ctx = JobContext(job=job, sessionmaker=sm, storage=storage, settings=Settings())
    await assemble_mod.assemble_chapter(ctx)
    await queue.finish_if_running(sm, job)  # what the runtime does after a plain return
    return job_id


async def _chapter(sm: SM, plan: ChapterPlan) -> ChapterAudio:
    async with sm() as s:
        row = await s.get(
            ChapterAudio, {"render_id": plan.render_id, "chapter_id": plan.chapter_id}
        )
        assert row is not None
        return row


async def _jobs(sm: SM, kind: JobKind) -> list[Job]:
    async with sm() as s:
        return list(await s.scalars(select(Job).where(Job.kind == kind).order_by(Job.id)))


async def _set_done(sm: SM, render_id: uuid.UUID, chapter_id: uuid.UUID) -> None:
    async with session_scope(sm) as s:
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id)
            .values(status=C.DONE)
        )


@contextlib.asynccontextmanager
async def _listener(url: str) -> AsyncIterator[asyncio.Queue[Event]]:
    received: asyncio.Queue[Event] = asyncio.Queue()
    connected = asyncio.Event()

    async def run() -> None:
        async for event in listen(url, on_connect=connected.set):
            received.put_nowait(event)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(connected.wait(), 5)
        yield received
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _drain(received: asyncio.Queue[Event], wait_s: float = 0.5) -> list[Event]:
    await asyncio.sleep(wait_s)
    events: list[Event] = []
    while not received.empty():
        events.append(received.get_nowait())
    return events


# ---- tests ------------------------------------------------------------------------------------


def test_handlers_registered() -> None:
    handlers = load_handlers()
    assert handlers[JobKind.ASSEMBLE_CHAPTER] is assemble_mod.assemble_chapter
    assert handlers[JobKind.SEND_PUSH] is send_push


async def test_assembles_first_chapter(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
) -> None:
    sm = db_sessionmaker
    refs, plan = await _setup(sm, minio_storage)

    async with _listener(migrated_db_url) as received:
        job_id = await _run(sm, minio_storage, plan, prio=7)
        events = await _drain(received)

    # Objects under the plan's content-addressed names.
    head = minio_storage.head(plan.audio_key)
    assert head is not None and head["ContentType"] == "audio/mp4"
    m4a = minio_storage.get_bytes(plan.audio_key)
    assert m4a[4:8] == b"ftyp"
    timings_head = minio_storage.head(plan.timings_key)
    assert timings_head is not None and timings_head["ContentType"] == "application/json"
    timings = json.loads(minio_storage.get_bytes(plan.timings_key))
    assert set(timings) == {"chapter_id", "chapter_key", "duration_ms", "segments"}
    assert timings["chapter_id"] == str(plan.chapter_id)
    assert timings["chapter_key"] == plan.chapter_key
    assert [s["idx"] for s in timings["segments"]] == [s.idx for s in plan.segments]
    for entry, seg in zip(timings["segments"], plan.segments, strict=True):
        assert set(entry) == {"idx", "para", "kind", "start_ms", "end_ms", "text"}
        assert entry["text"] == seg.text_display and entry["kind"] == seg.kind.value
        assert 0 <= entry["start_ms"] < entry["end_ms"] <= timings["duration_ms"]

    # Chapter row.
    row = await _chapter(sm, plan)
    assert row.status is C.DONE
    assert (row.audio_key, row.timings_key) == (plan.audio_key, plan.timings_key)
    assert row.chapter_key == plan.chapter_key
    assert row.duration_ms == timings["duration_ms"] > 0
    assert row.done_chars == row.total_chars == plan.total_chars

    # Job done, push queued with the chapter's priority, chapter_ready after commit.
    assert (await get_job(sm, job_id)).status is JobStatus.DONE
    (push,) = await _jobs(sm, JobKind.SEND_PUSH)
    assert push.status is JobStatus.QUEUED and push.priority == 7
    assert (push.render_id, push.chapter_id) == (plan.render_id, plan.chapter_id)
    assert push.payload == {
        "book_id": str(refs.book_id),
        "render_id": str(plan.render_id),
        "chapter_id": str(plan.chapter_id),
        "chapter_idx": 0,
        "milestone": "first_chapter",
    }
    assert [e.type for e in events] == [EventType.CHAPTER_READY]
    assert events[0].data == {
        "book_id": str(refs.book_id),
        "render_id": str(plan.render_id),
        "chapter_id": str(plan.chapter_id),
        "chapter_idx": 0,
        "duration_ms": row.duration_ms,
        "chapter_key": plan.chapter_key,
    }

    # Assembly speed sample recorded.
    async with sm() as s:
        speed = await get_assemble_speed(s)
    assert speed is not None and speed.samples == 1 and speed.s_per_audio_s > 0

    # Re-running an already-done chapter changes nothing.
    again = await _run(sm, minio_storage, plan)
    assert (await get_job(sm, again)).status is JobStatus.DONE
    assert len(await _jobs(sm, JobKind.SEND_PUSH)) == 1
    assert (await _chapter(sm, plan)).updated_at == row.updated_at
    async with sm() as s:
        assert (await get_assemble_speed(s)) == speed

    # send_push accepts the payload (no devices registered: nothing to send).
    claimed = await queue.claim(sm, [JobKind.SEND_PUSH], "test")
    assert claimed is not None
    await send_push(
        JobContext(job=claimed, sessionmaker=sm, storage=minio_storage, settings=Settings())
    )


async def test_last_chapter_emits_book_done_and_updates_speed(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
) -> None:
    sm = db_sessionmaker
    refs, plan = await _setup(sm, minio_storage, chapter=1)
    await _set_done(sm, plan.render_id, refs.chapter_ids[0])
    async with session_scope(sm) as s:
        s.add(Setting(key=ASSEMBLE_SPEED_KEY, value={"s_per_audio_s": 1.0, "samples": 4}))

    async with _listener(migrated_db_url) as received:
        await _run(sm, minio_storage, plan, prio=101)
        events = await _drain(received)

    assert [e.type for e in events] == [EventType.CHAPTER_READY, EventType.BOOK_DONE]
    assert events[1].data == {"book_id": str(refs.book_id), "render_id": str(plan.render_id)}
    (push,) = await _jobs(sm, JobKind.SEND_PUSH)
    assert push.payload["milestone"] == "book_done" and push.payload["chapter_idx"] == 1
    assert push.priority == 101

    async with sm() as s:
        speed = await get_assemble_speed(s)
    assert speed is not None and speed.samples == 5
    assert speed.s_per_audio_s != 1.0


async def test_middle_chapter_has_no_milestone(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    _, plan = await _setup(sm, minio_storage, chapter=1)
    await _run(sm, minio_storage, plan)
    (push,) = await _jobs(sm, JobKind.SEND_PUSH)
    assert push.payload["milestone"] is None


async def test_failed_segment_becomes_silence(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    _, plan = await _setup(sm, minio_storage, skip=[1])
    failed = plan.segments[1]
    async with session_scope(sm) as s:
        s.add(
            SegmentFailure(
                render_id=plan.render_id,
                segment_key=failed.segment_key,
                chapter_id=plan.chapter_id,
                error="EngineError",
                attempts=3,
            )
        )

    job_id = await _run(sm, minio_storage, plan)

    assert (await get_job(sm, job_id)).status is JobStatus.DONE
    row = await _chapter(sm, plan)
    assert row.status is C.DONE and row.audio_key == plan.audio_key
    timings = json.loads(minio_storage.get_bytes(plan.timings_key))
    assert [s["idx"] for s in timings["segments"]] == [0, 1, 2]  # text still shown
    assert await _jobs(sm, JobKind.SYNTH_CHAPTER) == []


async def test_missing_wav_without_failure_resynthesizes(
    db_sessionmaker: SM, minio_storage: Storage
) -> None:
    sm = db_sessionmaker
    _, plan = await _setup(sm, minio_storage, skip=[2])
    async with session_scope(sm) as s:  # fewer than 3 attempts is not a final failure
        s.add(
            SegmentFailure(
                render_id=plan.render_id,
                segment_key=plan.segments[2].segment_key,
                chapter_id=plan.chapter_id,
                attempts=1,
            )
        )

    job_id = await _run(sm, minio_storage, plan, prio=5)

    assert (await get_job(sm, job_id)).status is JobStatus.DONE
    row = await _chapter(sm, plan)
    assert row.status is C.PENDING and row.audio_key is None
    assert not minio_storage.exists(plan.audio_key)
    (synth,) = await _jobs(sm, JobKind.SYNTH_CHAPTER)
    assert synth.status is JobStatus.QUEUED and synth.priority == 5
    assert (synth.render_id, synth.chapter_id) == (plan.render_id, plan.chapter_id)
    assert synth.payload == {"render_id": str(plan.render_id), "chapter_id": str(plan.chapter_id)}
    assert await _jobs(sm, JobKind.SEND_PUSH) == []


async def test_text_edited_during_assembly_ends_stale(
    db_sessionmaker: SM, minio_storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = db_sessionmaker
    _, plan = await _setup(sm, minio_storage)
    real_upload = assemble_mod._upload

    async def upload_then_edit(storage: Storage, p: ChapterPlan, audio: Any) -> None:
        await real_upload(storage, p, audio)
        async with session_scope(sm) as s:
            await s.execute(
                update(Segment)
                .where(Segment.id == p.segments[1].segment_id)
                .values(text_tts="Một câu khác hẳn.")
            )

    monkeypatch.setattr(assemble_mod, "_upload", upload_then_edit)
    await _run(sm, minio_storage, plan, prio=3)

    row = await _chapter(sm, plan)
    assert row.status is C.STALE
    assert row.chapter_key == plan.chapter_key and row.audio_key == plan.audio_key
    assert minio_storage.exists(plan.audio_key)
    (synth,) = await _jobs(sm, JobKind.SYNTH_CHAPTER)
    assert synth.priority == priority.stale(plan.chapter_idx)
    assert synth.status is JobStatus.QUEUED


async def test_audio_error_propagates_for_retry(
    db_sessionmaker: SM, minio_storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = db_sessionmaker
    _, plan = await _setup(sm, minio_storage)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise AudioError("ffmpeg exited with 1")

    monkeypatch.setattr(assemble_mod, "build_chapter_audio", broken)
    with pytest.raises(AudioError):
        await _run(sm, minio_storage, plan)
    assert (await _chapter(sm, plan)).status is C.ASSEMBLING
    assert not minio_storage.exists(plan.audio_key)
