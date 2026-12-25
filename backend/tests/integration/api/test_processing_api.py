"""``POST /processing/{book_id}/{action}`` (G9)."""

import uuid

import httpx
import pytest
from sqlalchemy import select, update

from app.core.db import session_scope
from app.core.storage import Storage
from app.jobs import priority
from app.models import (
    Book,
    BookStatus,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
    Render,
)
from tests.factories import make_book
from tests.fixtures.build_epubs import epub2_ncx
from tests.integration.books.helpers import create_uploaded_book

from .conftest import assert_error
from .helpers import SM, jobs, make_voice, parsed_book

pytestmark = pytest.mark.integration


async def _confirmed(client: httpx.AsyncClient, sm: SM, storage: Storage):
    book_id = await parsed_book(sm, storage)
    voice_id = await make_voice(sm)
    resp = await client.post(f"/books/{book_id}/confirm", json={"voice_id": str(voice_id)})
    return book_id, uuid.UUID(resp.json()["render_id"])


async def _render(sm: SM, render_id: uuid.UUID) -> Render:
    async with sm() as s:
        render = await s.get(Render, render_id)
        assert render is not None
        return render


async def test_pause_resume(client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage):
    book_id, render_id = await _confirmed(client, db_sessionmaker, minio_storage)
    resp = await client.post(f"/processing/{book_id}/pause")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "action": "pause",
        "book_status": "ready",
        "book_deleted": False,
        "renders_changed": 1,
        "jobs_changed": 0,
    }
    assert (await _render(db_sessionmaker, render_id)).paused is True
    resp = await client.post(f"/processing/{book_id}/resume")
    assert resp.json()["renders_changed"] == 1
    assert (await _render(db_sessionmaker, render_id)).paused is False


async def test_cancel_ready_book_cancels_renders(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    book_id, render_id = await _confirmed(client, db_sessionmaker, minio_storage)
    resp = await client.post(f"/processing/{book_id}/cancel")
    assert resp.status_code == 200, resp.text
    assert resp.json()["renders_changed"] == 1 and resp.json()["jobs_changed"] == 3
    assert (await _render(db_sessionmaker, render_id)).cancelled_at is not None
    assert {j.status for j in await jobs(db_sessionmaker, JobKind.SYNTH_CHAPTER)} == {
        JobStatus.CANCELLED
    }


async def test_cancel_unconfirmed_book_deletes_it(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    book_id = await parsed_book(db_sessionmaker, minio_storage)
    resp = await client.post(f"/processing/{book_id}/cancel")
    assert resp.status_code == 200, resp.text
    assert resp.json()["book_deleted"] is True and resp.json()["book_status"] is None
    async with db_sessionmaker() as s:
        assert await s.get(Book, book_id) is None
    [job] = await jobs(db_sessionmaker, JobKind.DELETE_OBJECTS)
    assert job.payload["prefixes"][0] == f"books/{book_id}/"


async def test_retry_failed_book(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, epub2_ncx())
    async with session_scope(sm) as s:
        await s.execute(update(Book).where(Book.id == book_id).values(status=BookStatus.FAILED))

    resp = await client.post(f"/processing/{book_id}/retry")
    assert resp.status_code == 200, resp.text
    assert resp.json()["book_status"] == "uploaded"
    [job] = await jobs(sm, JobKind.PARSE_BOOK)
    assert job.payload == {"book_id": str(book_id)} and job.priority == priority.PARSE_BOOK

    # A failed parse job is re-queued rather than duplicated.
    async with session_scope(sm) as s:
        await s.execute(update(Job).values(status=JobStatus.FAILED, attempts=3))
        await s.execute(update(Book).where(Book.id == book_id).values(status=BookStatus.FAILED))
    resp = await client.post(f"/processing/{book_id}/retry")
    assert resp.status_code == 200, resp.text
    [job] = await jobs(sm, JobKind.PARSE_BOOK)
    assert job.status == JobStatus.QUEUED and job.attempts == 0

    # Without the source object the book cannot be retried.
    minio_storage.delete_keys([f"books/{book_id}/source.epub"])
    async with session_scope(sm) as s:
        await s.execute(update(Book).where(Book.id == book_id).values(status=BookStatus.FAILED))
    assert_error(await client.post(f"/processing/{book_id}/retry"), 409, "source_missing")


async def test_retry_failed_chapters(client: httpx.AsyncClient, db_sessionmaker: SM):
    sm = db_sessionmaker
    refs = await make_book(sm, chapters=[["a"], ["b"]], chapter_status=ChapterAudioStatus.FAILED)
    assert refs.render_id is not None
    async with session_scope(sm) as s:
        # Chapter 0 has a failed job; chapter 1 has none.
        s.add(
            Job(
                kind=JobKind.SYNTH_CHAPTER,
                payload={"render_id": str(refs.render_id), "chapter_id": str(refs.chapter_ids[0])},
                render_id=refs.render_id,
                chapter_id=refs.chapter_ids[0],
                priority=priority.background(0),
                status=JobStatus.FAILED,
                attempts=3,
            )
        )

    resp = await client.post(f"/processing/{refs.book_id}/retry")
    assert resp.status_code == 200, resp.text
    assert resp.json()["jobs_changed"] == 2  # one re-queued, one created
    synth = await jobs(sm, JobKind.SYNTH_CHAPTER)
    assert {j.chapter_id for j in synth} == set(refs.chapter_ids)
    assert all(j.status == JobStatus.QUEUED and j.attempts == 0 for j in synth)
    async with sm() as s:
        statuses = (
            await s.scalars(
                select(ChapterAudio.status).where(ChapterAudio.render_id == refs.render_id)
            )
        ).all()
    assert set(statuses) == {ChapterAudioStatus.PENDING}


async def test_prioritize_book(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    book_id, _ = await _confirmed(client, db_sessionmaker, minio_storage)
    resp = await client.post(f"/processing/{book_id}/prioritize")
    assert resp.status_code == 200, resp.text
    assert resp.json()["jobs_changed"] == 3
    synth = await jobs(db_sessionmaker, JobKind.SYNTH_CHAPTER)
    assert {j.priority for j in synth} == {priority.PRIORITIZE_BOOK}


async def test_unknown_action_and_book(client: httpx.AsyncClient):
    book_id = uuid.uuid4()
    assert_error(await client.post(f"/processing/{book_id}/explode"), 422, "validation_error")
    assert_error(await client.post(f"/processing/{book_id}/pause"), 404, "not_found")
