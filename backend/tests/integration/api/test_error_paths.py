"""Documented error codes that had no test: each one asserted through the API, plus the
state the server is left in."""

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select, update

from app.core.db import session_scope
from app.core.storage import Storage
from app.jobs import queue
from app.models import Book, BookStatus, Chapter, JobKind, Render
from tests.factories import make_book
from tests.fixtures.build_epubs import epub2_ncx, epub3_nav, image_bytes

from .conftest import assert_error
from .helpers import SM, init_upload, jobs, parsed_book

pytestmark = pytest.mark.integration


async def test_upload_that_bypassed_the_signed_checksum_is_rejected(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    """The object exists with the right size but was not uploaded through the presigned PUT
    (no stored checksum, other bytes): the book fails and the object is deleted."""
    data = epub2_ncx()
    resp = await init_upload(client, data)
    book_id = resp.json()["book"]["id"]
    other = epub3_nav()
    other = (other + b"\0" * len(data))[: len(data)]  # same size, different content
    key = f"books/{book_id}/source.epub"
    await asyncio.to_thread(minio_storage.put_bytes, key, other, "application/epub+zip")

    resp = await client.post(f"/books/{book_id}/uploaded")
    assert_error(resp, 422, "upload_invalid")
    assert "checksum" in resp.json()["error"]["message"]
    assert not minio_storage.exists(key)
    assert (await client.get(f"/books/{book_id}")).json()["status"] == "failed"
    assert await jobs(db_sessionmaker, JobKind.PARSE_BOOK) == []


async def test_cover_cannot_be_set_before_parsing(client: httpx.AsyncClient):
    resp = await init_upload(client, epub2_ncx())
    book_id = resp.json()["book"]["id"]
    resp = await client.put(
        f"/books/{book_id}/cover", files={"file": ("c.png", image_bytes(20, 20), "image/png")}
    )
    assert_error(resp, 409, "invalid_state")


async def test_metadata_edit_when_source_chapters_changed_is_a_conflict(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    book_id = await parsed_book(sm, minio_storage)
    async with session_scope(sm) as s:  # the DB no longer matches the stored EPUB
        await s.execute(
            update(Chapter).where(Chapter.book_id == book_id, Chapter.idx == 0).values(title="X")
        )
    resp = await client.patch(f"/books/{book_id}", json={"title": "Một tên khác"})
    assert_error(resp, 409, "resegment_failed")
    async with sm() as s:  # the whole edit was rolled back
        book = await s.get(Book, book_id)
        assert book is not None and book.title != "Một tên khác"


async def test_metadata_edit_without_spoken_change_does_not_resegment(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    book_id = await parsed_book(db_sessionmaker, minio_storage)
    resp = await client.patch(f"/books/{book_id}", json={"publisher": "NXB Trẻ"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["resegment"] is None


async def _cancelled_render(sm: SM) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    refs = await make_book(sm, chapters=[("Một", "Câu một."), ("Hai", "Câu hai.")])
    assert refs.render_id is not None
    async with session_scope(sm) as s:
        await queue.cancel_render(s, refs.render_id)
    return refs.book_id, refs.render_id, refs.chapter_ids[1]


async def test_cancelled_render_cannot_become_default(
    client: httpx.AsyncClient, db_sessionmaker: SM
):
    sm = db_sessionmaker
    _, render_id, _ = await _cancelled_render(sm)
    async with session_scope(sm) as s:
        await s.execute(update(Render).where(Render.id == render_id).values(is_default=False))
    resp = await client.patch(f"/renders/{render_id}", json={"is_default": True})
    assert_error(resp, 409, "render_cancelled")
    # Clearing the default is always allowed.
    resp = await client.patch(f"/renders/{render_id}", json={"is_default": False})
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_default"] is False


async def test_cancelled_render_chapter_cannot_be_prioritized(
    client: httpx.AsyncClient, db_sessionmaker: SM
):
    _, render_id, chapter_id = await _cancelled_render(db_sessionmaker)
    resp = await client.post(f"/renders/{render_id}/chapters/{chapter_id}/prioritize")
    assert_error(resp, 409, "render_cancelled")
    assert [j for j in await jobs(db_sessionmaker) if j.status == "queued"] == []


async def test_listening_on_a_cancelled_render_queues_no_lookahead(
    client: httpx.AsyncClient, db_sessionmaker: SM
):
    sm = db_sessionmaker
    book_id, render_id, _ = await _cancelled_render(sm)
    async with sm() as s:
        first = await s.scalar(
            select(Chapter.id).where(Chapter.book_id == book_id, Chapter.idx == 0)
        )
    resp = await client.put(
        f"/books/{book_id}/progress",
        json={
            "render_id": str(render_id),
            "chapter_id": str(first),
            "position_ms": 1000,
            "updated_at": datetime.now(UTC).isoformat(),
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["applied"] is True
    assert [j for j in await jobs(sm) if j.status == "queued"] == []


async def test_create_render_for_unknown_book(client: httpx.AsyncClient, db_sessionmaker: SM):
    refs = await make_book(db_sessionmaker, status=BookStatus.READY)
    resp = await client.post(
        f"/books/{uuid.uuid4()}/renders", json={"voice_id": str(refs.voice_id)}
    )
    assert_error(resp, 404, "not_found")
