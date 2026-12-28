"""``/books``: upload (D-2 against real MinIO), library, details, edits, cover, confirm, delete."""

import io
import re
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import func, select, update

from app.books import service as books_service
from app.core.config import Settings, get_settings
from app.core.db import session_scope
from app.core.events import EventType
from app.core.storage import Storage
from app.jobs import priority
from app.models import (
    Book,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    JobKind,
    JobStatus,
    PlaybackProgress,
    Render,
    Segment,
)
from app.render.plan import load_chapter_plan
from tests.factories import make_book
from tests.fixtures.build_epubs import epub2_ncx, epub3_nav, image_bytes

from .conftest import assert_error
from .helpers import SM, init_upload, jobs, make_voice, parsed_book, put_upload

pytestmark = pytest.mark.integration


# ---- Upload -----------------------------------------------------------------------------------


async def test_upload_flow(client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage):
    data = epub2_ncx()
    resp = await init_upload(client, data)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    book, upload = body["book"], body["upload"]
    assert book["status"] == "uploading"
    assert book["title"] == "Sách của tôi"
    assert book["size_bytes"] == len(data)
    assert upload["headers"]["Content-Type"] == "application/epub+zip"
    assert upload["headers"]["x-amz-checksum-sha256"]
    assert datetime.fromisoformat(upload["expires_at"]) > datetime.now(UTC)

    put = await put_upload(upload, data)
    assert put.status_code == 200, put.text
    assert minio_storage.exists(f"books/{book['id']}/source.epub")

    resp = await client.post(f"/books/{book['id']}/uploaded")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "uploaded"
    [job] = await jobs(db_sessionmaker, JobKind.PARSE_BOOK)
    assert job.payload == {"book_id": book["id"]}
    assert job.priority == priority.PARSE_BOOK
    assert job.status == JobStatus.QUEUED

    resp = await client.post(f"/books/{book['id']}/uploaded")  # reported twice
    assert_error(resp, 409, "invalid_state")


async def test_upload_wrong_body_is_rejected_by_minio(client: httpx.AsyncClient):
    resp = await init_upload(client, epub2_ncx())
    book, upload = resp.json()["book"], resp.json()["upload"]

    put = await put_upload(upload, epub3_nav())  # another file: checksum mismatch
    assert put.status_code == 400, put.text

    resp = await client.post(f"/books/{book['id']}/uploaded")
    assert_error(resp, 409, "upload_missing")


async def test_upload_size_mismatch_fails_the_book(
    client: httpx.AsyncClient,
    db_sessionmaker: SM,
    minio_storage: Storage,
    monkeypatch: pytest.MonkeyPatch,
):
    sent: list[tuple[EventType, dict[str, object]]] = []
    real_notify = books_service.events.notify

    async def spy(session: object, type_: EventType, data: dict[str, object]) -> None:
        sent.append((type_, data))
        await real_notify(session, type_, data)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(books_service.events, "notify", spy)
    data = epub2_ncx()
    resp = await init_upload(client, data, size_bytes=len(data) + 1)
    book, upload = resp.json()["book"], resp.json()["upload"]
    assert (await put_upload(upload, data)).status_code == 200

    resp = await client.post(f"/books/{book['id']}/uploaded")
    assert_error(resp, 422, "upload_invalid")

    assert not minio_storage.exists(f"books/{book['id']}/source.epub")
    assert (await client.get(f"/books/{book['id']}")).json()["status"] == "failed"
    assert await jobs(db_sessionmaker, JobKind.PARSE_BOOK) == []
    failed = [d for t, d in sent if t is EventType.BOOK_FAILED]
    assert len(failed) == 1 and failed[0]["code"] == "upload_invalid"


async def test_upload_not_an_epub_fails_the_book(client: httpx.AsyncClient, minio_storage: Storage):
    data = b"this is plain text, not a zip file at all"
    resp = await init_upload(client, data, filename="fake.epub")
    book, upload = resp.json()["book"], resp.json()["upload"]
    assert (await put_upload(upload, data)).status_code == 200

    resp = await client.post(f"/books/{book['id']}/uploaded")
    assert_error(resp, 422, "upload_invalid")
    assert not minio_storage.exists(f"books/{book['id']}/source.epub")


async def test_init_duplicate_returns_existing_book(client: httpx.AsyncClient, db_sessionmaker: SM):
    data = epub2_ncx()
    first = await init_upload(client, data)
    book_id = first.json()["book"]["id"]

    again = await init_upload(client, data, filename="other name.epub")  # still uploading
    assert again.status_code == 200, again.text
    assert again.json()["book"]["id"] == book_id
    assert again.json()["upload"] is not None  # a fresh URL to finish the upload

    async with session_scope(db_sessionmaker) as s:
        await s.execute(update(Book).values(status=BookStatus.REVIEW))
    done = await init_upload(client, data)
    assert done.status_code == 200
    assert done.json()["book"]["id"] == book_id
    assert done.json()["upload"] is None


async def test_init_validation(client: httpx.AsyncClient, settings: Settings):
    big = await client.post(
        "/books/init",
        json={
            "sha256": "a" * 64,
            "filename": "x.epub",
            "size_bytes": settings.max_upload_bytes + 1,
        },
    )
    assert_error(big, 413, "payload_too_large")
    docx = await client.post(
        "/books/init", json={"sha256": "a" * 64, "filename": "x.docx", "size_bytes": 10}
    )
    assert_error(docx, 415, "unsupported_format")
    bad_sha = await client.post(
        "/books/init", json={"sha256": "xyz", "filename": "x.epub", "size_bytes": 10}
    )
    assert_error(bad_sha, 422, "validation_error")


# ---- Library and details ----------------------------------------------------------------------


async def test_list_filters_and_order(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    refs = await make_book(sm, chapters=[["a", "b"], ["c"]])
    other = await make_book(sm, with_render=False, status=BookStatus.REVIEW)
    async with session_scope(sm) as s:
        await s.execute(
            update(Book)
            .where(Book.id == refs.book_id)
            .values(title="Dế mèn phiêu lưu ký", authors=["Tô Hoài"], tags=["thiếu nhi"])
        )
        await s.execute(
            update(Book)
            .where(Book.id == other.book_id)
            .values(title="Số đỏ", authors=["Vũ Trọng Phụng"], series="S")
        )
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.chapter_id == refs.chapter_ids[0])
            .values(status=ChapterAudioStatus.DONE)
        )
        assert refs.render_id is not None
        s.add(
            PlaybackProgress(
                book_id=refs.book_id,
                render_id=refs.render_id,
                chapter_id=refs.chapter_ids[1],
                position_ms=1234,
                updated_at=datetime.now(UTC),
            )
        )

    resp = await client.get("/books")
    assert resp.status_code == 200, resp.text
    books = resp.json()
    # The created-later book comes second: the listened one sorts first.
    assert [b["id"] for b in books] == [str(refs.book_id), str(other.book_id)]
    first = books[0]
    assert first["default_render"] == {
        "id": str(refs.render_id),
        "chapters_total": 2,
        "chapters_done": 1,
    }
    assert first["progress"]["position_ms"] == 1234
    assert first["progress"]["chapter_id"] == str(refs.chapter_ids[1])
    assert books[1]["default_render"] is None and books[1]["progress"] is None

    async def ids(**params: str) -> list[str]:
        r = await client.get("/books", params=params)
        assert r.status_code == 200, r.text
        return [b["id"] for b in r.json()]

    assert await ids(q="dế mèn") == [str(refs.book_id)]
    assert await ids(q="trọng") == [str(other.book_id)]  # author match
    assert await ids(q="%") == []  # wildcards are literal
    assert await ids(status="review") == [str(other.book_id)]
    assert await ids(author="Tô Hoài") == [str(refs.book_id)]
    assert await ids(series="S") == [str(other.book_id)]
    assert await ids(tag="thiếu nhi") == [str(refs.book_id)]


async def test_get_book_details(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    book_id = await parsed_book(db_sessionmaker, minio_storage)
    resp = await client.get(f"/books/{book_id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "review"
    assert body["metadata_extracted"]["title"] == body["title"]
    assert [c["idx"] for c in body["chapters"]] == [0, 1, 2]
    assert all(c["status"] is None for c in body["chapters"])
    assert all(c["selected"] for c in body["chapters"])  # no front/back matter here
    assert body["renders"] == [] and body["default_render_id"] is None
    # Cost shown before confirming: characters sent to TTS x credits per char of the engine.
    async with db_sessionmaker() as s:
        tts_chars = await s.scalar(
            select(func.sum(func.length(Segment.text_tts)))
            .join(Chapter, Chapter.id == Segment.chapter_id)
            .where(Chapter.book_id == book_id)
        )
    assert tts_chars and body["tts_chars"] == tts_chars
    assert body["estimated_tts_credits"] == {
        "elevenlabs": round(tts_chars * 0.4, 1),
        "fake": 0.0,
    }

    assert_error(await client.get(f"/books/{uuid.uuid4()}"), 404, "not_found")


# ---- Metadata edits ---------------------------------------------------------------------------


async def test_patch_display_fields_does_not_resegment(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    book_id = await parsed_book(db_sessionmaker, minio_storage)
    resp = await client.patch(
        f"/books/{book_id}",
        json={"description": "Mô tả", "tags": [" a ", "", "b"], "series": "X", "series_index": 2},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["resegment"] is None
    assert body["book"]["description"] == "Mô tả"
    assert body["book"]["tags"] == ["a", "b"]
    assert body["book"]["series_index"] == 2

    resp = await client.patch(f"/books/{book_id}", json={"series": None})  # clear
    assert resp.json()["book"]["series"] is None
    assert_error(
        await client.patch(f"/books/{book_id}", json={"title": None}), 422, "validation_error"
    )


async def _intro(sm: SM, book_id: uuid.UUID) -> str:
    async with sm() as s:
        return (
            await s.scalars(
                select(Segment.text_tts)
                .join(Chapter, Chapter.id == Segment.chapter_id)
                .where(Chapter.book_id == book_id, Chapter.idx == 0, Segment.idx == 0)
            )
        ).one()


async def test_patch_spoken_title_resegments_review_book(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    book_id = await parsed_book(db_sessionmaker, minio_storage)
    resp = await client.patch(f"/books/{book_id}", json={"spoken_title": "Xách mẫu"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["resegment"] == {"chapters_changed": 1, "chapters_stale": 0}
    assert (await _intro(db_sessionmaker, book_id)).startswith("Xách mẫu")

    # Same value again: nothing to do.
    resp = await client.patch(f"/books/{book_id}", json={"spoken_title": "Xách mẫu"})
    assert resp.json()["resegment"] is None


async def test_patch_language_marks_done_chapters_stale(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    book_id = await parsed_book(sm, minio_storage)
    voice_id = await make_voice(sm)
    resp = await client.post(f"/books/{book_id}/confirm", json={"voice_id": str(voice_id)})
    render_id = uuid.UUID(resp.json()["render_id"])
    async with session_scope(sm) as s:
        rows = (
            await s.scalars(select(ChapterAudio).where(ChapterAudio.render_id == render_id))
        ).all()
        for row in rows:
            plan = await load_chapter_plan(s, render_id, row.chapter_id)
            row.status = ChapterAudioStatus.DONE
            row.chapter_key = plan.chapter_key

    resp = await client.patch(f"/books/{book_id}", json={"authors": ["Người Khác"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["resegment"] == {"chapters_changed": 1, "chapters_stale": 1}
    detail = (await client.get(f"/books/{book_id}")).json()
    assert [c["status"] for c in detail["chapters"]] == ["stale", "done", "done"]


# ---- Cover ------------------------------------------------------------------------------------


def _png(color: str, size: tuple[int, int] = (1600, 800)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


async def test_cover_upload(client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage):
    refs = await make_book(db_sessionmaker, with_render=False, status=BookStatus.REVIEW)
    url = f"/books/{refs.book_id}/cover"

    resp = await client.put(url, files={"file": ("c.png", _png("red"), "image/png")})
    assert resp.status_code == 200, resp.text
    cover_url = resp.json()["cover_url"]
    async with httpx.AsyncClient() as http:
        image = (await http.get(cover_url)).content
    with Image.open(io.BytesIO(image)) as img:
        assert img.format == "JPEG" and max(img.size) == 1200
    async with db_sessionmaker() as s:
        first_key = (await s.get(Book, refs.book_id)).cover_key  # pyright: ignore[reportOptionalMemberAccess]
    assert first_key and re.fullmatch(rf"books/{refs.book_id}/cover-[0-9a-f]{{8}}\.jpg", first_key)

    resp = await client.put(url, files={"file": ("c.png", _png("blue"), "image/png")})
    assert resp.status_code == 200, resp.text
    [job] = await jobs(db_sessionmaker, JobKind.DELETE_OBJECTS)
    assert job.payload == {"keys": [first_key]}
    assert job.priority == priority.MAINTENANCE

    bad = await client.put(url, files={"file": ("c.png", b"not an image", "image/png")})
    assert_error(bad, 422, "invalid_image")


async def test_cover_too_large(
    client: httpx.AsyncClient, app: FastAPI, settings: Settings, db_sessionmaker: SM
):
    refs = await make_book(db_sessionmaker, with_render=False, status=BookStatus.REVIEW)
    small = settings.model_copy(update={"max_cover_bytes": 100})
    app.dependency_overrides[get_settings] = lambda: small
    data = image_bytes(50, 50)
    assert len(data) > 100
    resp = await client.put(
        f"/books/{refs.book_id}/cover", files={"file": ("c.png", data, "image/png")}
    )
    assert_error(resp, 413, "payload_too_large")


# ---- Confirm and delete -----------------------------------------------------------------------


async def test_confirm_creates_default_render_and_jobs(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    book_id = await parsed_book(sm, minio_storage)
    voice_id = await make_voice(sm)

    resp = await client.post(f"/books/{book_id}/confirm", json={"voice_id": str(voice_id)})
    assert resp.status_code == 200, resp.text
    render_id = uuid.UUID(resp.json()["render_id"])

    async with sm() as s:
        book = await s.get(Book, book_id)
        assert book is not None
        assert book.status == BookStatus.READY and book.metadata_confirmed_at is not None
        render = await s.get(Render, render_id)
        assert render is not None
        assert (render.engine, render.engine_version, render.is_default) == ("fake", "1", True)
        chapters = (
            await s.scalars(select(Chapter).where(Chapter.book_id == book_id).order_by(Chapter.idx))
        ).all()
        for chapter in chapters:
            audio = await s.get(ChapterAudio, (render_id, chapter.id))
            assert audio is not None and audio.status == ChapterAudioStatus.PENDING
            texts = (
                await s.scalars(select(Segment.text_tts).where(Segment.chapter_id == chapter.id))
            ).all()
            assert audio.total_chars == sum(len(t) for t in texts) > 0
    synth = await jobs(sm, JobKind.SYNTH_CHAPTER)
    by_chapter = {j.chapter_id: j for j in synth}
    assert [by_chapter[c.id].priority for c in chapters] == [
        priority.FIRST_CHAPTER,
        priority.background(1),
        priority.background(2),
    ]
    assert all(j.render_id == render_id for j in synth)
    assert by_chapter[chapters[0].id].payload == {
        "render_id": str(render_id),
        "chapter_id": str(chapters[0].id),
    }

    detail = (await client.get(f"/books/{book_id}")).json()
    assert detail["default_render_id"] == str(render_id)
    assert [c["status"] for c in detail["chapters"]] == ["pending"] * 3
    assert detail["renders"][0]["voice_name"] == "Giọng A"

    again = await client.post(f"/books/{book_id}/confirm", json={"voice_id": str(voice_id)})
    assert_error(again, 409, "invalid_state")


async def test_confirm_errors(client: httpx.AsyncClient, db_sessionmaker: SM):
    refs = await make_book(db_sessionmaker, with_render=False, status=BookStatus.REVIEW)
    url = f"/books/{refs.book_id}/confirm"
    assert_error(
        await client.post(url, json={"voice_id": str(uuid.uuid4())}), 404, "voice_not_found"
    )
    unknown = await make_voice(db_sessionmaker, engine="nope")
    assert_error(await client.post(url, json={"voice_id": str(unknown)}), 422, "unknown_engine")
    async with db_sessionmaker() as s:
        assert (await s.get(Book, refs.book_id)).status == BookStatus.REVIEW  # pyright: ignore[reportOptionalMemberAccess]


async def test_delete_book(client: httpx.AsyncClient, db_sessionmaker: SM):
    refs = await make_book(db_sessionmaker)
    resp = await client.delete(f"/books/{refs.book_id}")
    assert resp.status_code == 204, resp.text
    async with db_sessionmaker() as s:
        assert await s.get(Book, refs.book_id) is None
        assert await s.get(Render, refs.render_id) is None
    [job] = await jobs(db_sessionmaker, JobKind.DELETE_OBJECTS)
    assert job.payload == {"prefixes": [f"books/{refs.book_id}/", f"audio/{refs.book_id}/"]}
    assert job.priority == priority.MAINTENANCE

    assert_error(await client.delete(f"/books/{refs.book_id}"), 404, "not_found")
