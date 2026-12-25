"""Renders: create, status, audio URLs, prioritize a chapter, default render."""

import uuid

import httpx
import pytest
from sqlalchemy import select, update

from app.core.db import session_scope
from app.core.storage import Storage
from app.jobs import priority, queue
from app.models import BookStatus, ChapterAudio, ChapterAudioStatus, Job, JobKind, JobStatus, Render
from tests.factories import make_book

from .conftest import assert_error
from .helpers import SM, jobs, make_voice, parsed_book

pytestmark = pytest.mark.integration


async def _confirmed_book(client: httpx.AsyncClient, sm: SM, storage: Storage):
    book_id = await parsed_book(sm, storage)
    voice_id = await make_voice(sm)
    resp = await client.post(f"/books/{book_id}/confirm", json={"voice_id": str(voice_id)})
    assert resp.status_code == 200, resp.text
    return book_id, uuid.UUID(resp.json()["render_id"])


async def test_create_second_render(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    book_id, first = await _confirmed_book(client, sm, minio_storage)
    other_voice = await make_voice(sm, name="Giọng B")
    url = f"/books/{book_id}/renders"

    resp = await client.post(url, json={"voice_id": str(other_voice)})
    assert resp.status_code == 201, resp.text
    second = uuid.UUID(resp.json()["render_id"])
    second_jobs = [j for j in await jobs(sm, JobKind.SYNTH_CHAPTER) if j.render_id == second]
    assert sorted(j.priority for j in second_jobs) == [priority.background(i) for i in range(3)]

    assert_error(await client.post(url, json={"voice_id": str(other_voice)}), 409, "render_exists")

    render = (await client.get(f"/renders/{second}")).json()
    assert render["is_default"] is False and render["voice_name"] == "Giọng B"
    assert [c["idx"] for c in render["chapters"]] == [0, 1, 2]
    assert all(c["status"] == "pending" and c["total_chars"] > 0 for c in render["chapters"])
    assert all(c["done_chars"] == 0 for c in render["chapters"])

    # Make it the default; the previous default is unset.
    resp = await client.patch(f"/renders/{second}", json={"is_default": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_default"] is True
    assert (await client.get(f"/renders/{first}")).json()["is_default"] is False
    assert (await client.get(f"/books/{book_id}")).json()["default_render_id"] == str(second)


async def test_create_render_resumes_a_cancelled_one(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    book_id, render_id = await _confirmed_book(client, sm, minio_storage)
    async with session_scope(sm) as s:
        await queue.cancel_render(s, render_id)
        voice_id = (await s.get(Render, render_id)).voice_id  # pyright: ignore[reportOptionalMemberAccess]

    resp = await client.post(
        f"/books/{book_id}/renders", json={"voice_id": str(voice_id), "make_default": True}
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["render_id"] == str(render_id)
    render = (await client.get(f"/renders/{render_id}")).json()
    assert render["cancelled"] is False and render["is_default"] is True
    queued = [j for j in await jobs(sm, JobKind.SYNTH_CHAPTER) if j.status == JobStatus.QUEUED]
    assert len(queued) == 3


async def test_resume_after_cancel_reassembles_chapters_that_were_waiting(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    """Regression (system tests): cancel while a chapter waits for assembly, then resume."""
    sm = db_sessionmaker
    book_id, render_id = await _confirmed_book(client, sm, minio_storage)
    async with session_scope(sm) as s:
        voice_id = (await s.get(Render, render_id)).voice_id  # pyright: ignore[reportOptionalMemberAccess]
        chapter_id = await s.scalar(
            select(ChapterAudio.chapter_id)
            .join(Job, Job.chapter_id == ChapterAudio.chapter_id)
            .where(ChapterAudio.render_id == render_id, Job.priority == priority.FIRST_CHAPTER)
        )
        assert chapter_id is not None
        # Chapter 1 synthesized: its synth job is done and its assembly is queued.
        await s.execute(
            update(Job)
            .where(Job.render_id == render_id, Job.chapter_id == chapter_id)
            .values(status=JobStatus.DONE)
        )
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id)
            .values(status=ChapterAudioStatus.ASSEMBLING)
        )
        await queue.enqueue(
            s,
            JobKind.ASSEMBLE_CHAPTER,
            {"render_id": str(render_id), "chapter_id": str(chapter_id)},
            priority=priority.FIRST_CHAPTER,
            render_id=render_id,
            chapter_id=chapter_id,
        )

    resp = await client.post(f"/processing/{book_id}/cancel")
    assert resp.status_code == 200, resp.text
    resp = await client.post(f"/books/{book_id}/renders", json={"voice_id": str(voice_id)})
    assert resp.status_code == 201, resp.text

    chapter = next(
        c
        for c in (await client.get(f"/renders/{render_id}")).json()["chapters"]
        if c["chapter_id"] == str(chapter_id)
    )
    assert chapter["status"] == "pending"
    active = [
        j
        for j in await jobs(sm)
        if j.chapter_id == chapter_id and j.status in (JobStatus.QUEUED, JobStatus.RUNNING)
    ]
    assert [j.kind for j in active] == [JobKind.SYNTH_CHAPTER], "nothing would finish the chapter"


async def test_create_render_needs_ready_book(client: httpx.AsyncClient, db_sessionmaker: SM):
    refs = await make_book(db_sessionmaker, with_render=False, status=BookStatus.REVIEW)
    resp = await client.post(
        f"/books/{refs.book_id}/renders", json={"voice_id": str(refs.voice_id)}
    )
    assert_error(resp, 409, "book_not_ready")
    assert_error(await client.get(f"/renders/{uuid.uuid4()}"), 404, "not_found")


async def test_chapter_audio_urls(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    refs = await make_book(db_sessionmaker, chapters=[["a"], ["b"]])
    render_id, (done_id, pending_id) = refs.render_id, refs.chapter_ids
    audio_key = f"audio/{refs.book_id}/{render_id}/{done_id}-abcdef12.m4a"
    timings_key = f"audio/{refs.book_id}/{render_id}/{done_id}-abcdef12.timings.json"
    minio_storage.put_bytes(audio_key, b"m4a-bytes", "audio/mp4")
    minio_storage.put_bytes(timings_key, b'{"segments": []}', "application/json")
    async with session_scope(db_sessionmaker) as s:
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == done_id)
            .values(
                status=ChapterAudioStatus.DONE,
                audio_key=audio_key,
                timings_key=timings_key,
                chapter_key="abcdef12" + "0" * 56,
                duration_ms=4321,
            )
        )

    resp = await client.get(f"/renders/{render_id}/chapters/{done_id}/audio")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["duration_ms"] == 4321 and body["chapter_key"].startswith("abcdef12")
    async with httpx.AsyncClient() as http:
        assert (await http.get(body["audio_url"])).content == b"m4a-bytes"
        ranged = await http.get(body["audio_url"], headers={"Range": "bytes=0-2"})
        assert ranged.status_code == 206 and ranged.content == b"m4a"
        assert (await http.get(body["timings_url"])).json() == {"segments": []}

    resp = await client.get(f"/renders/{render_id}/chapters/{pending_id}/audio")
    assert_error(resp, 409, "not_ready")
    resp = await client.get(f"/renders/{render_id}/chapters/{uuid.uuid4()}/audio")
    assert_error(resp, 404, "not_found")


async def test_prioritize_chapter(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    book_id, render_id = await _confirmed_book(client, sm, minio_storage)
    render = (await client.get(f"/renders/{render_id}")).json()
    ch1, ch2 = render["chapters"][1]["chapter_id"], render["chapters"][2]["chapter_id"]

    # A queued synth job is moved to OPEN_CHAPTER.
    resp = await client.post(f"/renders/{render_id}/chapters/{ch1}/prioritize")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "pending", "jobs_reprioritized": 1, "job_enqueued": False}
    job = next(j for j in await jobs(sm) if str(j.chapter_id) == ch1)
    assert job.priority == priority.OPEN_CHAPTER

    # A failed chapter without a job gets one, and goes back to pending.
    async with session_scope(sm) as s:
        await s.execute(
            update(Job).where(Job.chapter_id == uuid.UUID(ch2)).values(status=JobStatus.FAILED)
        )
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.chapter_id == uuid.UUID(ch2))
            .values(status=ChapterAudioStatus.FAILED)
        )
    resp = await client.post(f"/renders/{render_id}/chapters/{ch2}/prioritize")
    assert resp.json() == {"status": "pending", "jobs_reprioritized": 0, "job_enqueued": True}
    async with sm() as s:
        new = (
            await s.scalars(
                select(Job).where(Job.chapter_id == uuid.UUID(ch2), Job.status == JobStatus.QUEUED)
            )
        ).one()
    assert new.priority == priority.OPEN_CHAPTER and new.kind == JobKind.SYNTH_CHAPTER
