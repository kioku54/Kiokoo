"""PDF/TXT upload → parse → review → preview, and ISBN suggestions (M3.3, M3.6), end to end
against Postgres and MinIO. Open Library is an ``httpx.MockTransport``: no network."""

import hashlib
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.api.routers.books import get_isbn_transport
from app.books.isbn_lookup import clear_shared_cache
from app.core.config import Settings
from app.core.db import session_scope
from app.core.storage import Storage
from app.models import Book, JobStatus
from tests.fixtures.build_pdfs import LOREM_VI, OutlineItem, build_pdf, prose_lines
from tests.integration.books.helpers import run_parse

from .conftest import assert_error
from .helpers import SM, init_upload, put_upload

pytestmark = pytest.mark.integration

ISBN13 = "9780306406157"
LONG_TXT = (
    "Truyện dài\n\nChương 1\n\n" + "\n\n".join([LOREM_VI] * 20) + "\n\nChương 2\n\nNgắn thôi.\n"
)


def pdf_with_outline() -> bytes:
    pages = [
        prose_lines(6, seed=f"Trang {n} có lời mở đầu riêng. {LOREM_VI}")
        for n in ("một", "hai mươi", "ba trăm lẻ năm")
    ]
    outline = [OutlineItem("Một", 0), OutlineItem("Hai", 1), OutlineItem("Ba", 2)]
    return build_pdf(pages, outline=outline, info={"/Title": "Sách PDF"})


async def upload_and_parse(
    client: httpx.AsyncClient,
    sm: SM,
    storage: Storage,
    data: bytes,
    filename: str,
    content_type: str | None = None,
) -> dict[str, Any]:
    payload_extra = {} if content_type is None else {"content_type": content_type}
    resp = await client.post(
        "/books/init",
        json={
            "sha256": hashlib.sha256(data).hexdigest(),
            "filename": filename,
            "size_bytes": len(data),
            **payload_extra,
        },
    )
    assert resp.status_code == 201, resp.text
    book, upload = resp.json()["book"], resp.json()["upload"]
    assert (await put_upload(upload, data)).status_code == 200
    resp = await client.post(f"/books/{book['id']}/uploaded")
    assert resp.status_code == 200, resp.text
    assert await run_parse(sm, storage, uuid.UUID(book["id"])) is JobStatus.DONE
    return {"book": book, "upload": upload}


async def test_pdf_upload_to_review_and_preview(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
) -> None:
    data = pdf_with_outline()
    started = await upload_and_parse(client, db_sessionmaker, minio_storage, data, "sach.pdf")
    book_id = started["book"]["id"]
    assert started["book"]["format"] == "pdf"
    assert started["upload"]["headers"]["Content-Type"] == "application/pdf"
    assert minio_storage.exists(f"books/{book_id}/source.pdf")

    detail = (await client.get(f"/books/{book_id}")).json()
    assert detail["status"] == "review" and detail["title"] == "Sách PDF"
    assert [c["title"] for c in detail["chapters"]] == ["Một", "Hai", "Ba"]

    resp = await client.get(f"/books/{book_id}/preview", params={"chars": 100})
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["format"] == "pdf"
    assert [c["title"] for c in preview["chapters"]] == ["Một", "Hai", "Ba"]
    first = preview["chapters"][0]
    assert first["truncated"] is True
    assert first["text"].startswith("Trang một có lời mở đầu riêng. Năm ấy, ông Earnshaw")
    assert len(first["text"]) <= 101 and first["text"].endswith("…")
    assert "Sách PDF" not in first["text"]  # the spoken intro is not part of the preview


async def test_txt_upload_by_content_type_and_short_chapter_preview(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
) -> None:
    data = LONG_TXT.encode("utf-16")
    started = await upload_and_parse(
        client, db_sessionmaker, minio_storage, data, "Truyen dai", content_type="text/plain"
    )
    book_id = started["book"]["id"]
    assert started["book"]["format"] == "txt"
    assert started["book"]["title"] == "Truyen dai"

    preview = (await client.get(f"/books/{book_id}/preview")).json()
    long_chapter, short_chapter = preview["chapters"]
    assert long_chapter["truncated"] is True and len(long_chapter["text"]) <= 601
    assert "\n" in long_chapter["text"]  # paragraphs are separated
    assert short_chapter == {
        **short_chapter,
        "title": "Chương 2",
        "text": "Chương 2\nNgắn thôi.",
        "truncated": False,
    }

    assert_error(
        await client.get(f"/books/{book_id}/preview", params={"chars": 10}), 422, "validation_error"
    )
    assert_error(await client.get(f"/books/{uuid.uuid4()}/preview"), 404, "not_found")


async def test_upload_whose_bytes_do_not_match_the_extension_is_rejected(
    client: httpx.AsyncClient, minio_storage: Storage
) -> None:
    data = LONG_TXT.encode()
    resp = await init_upload(client, data, filename="fake.pdf")
    book, upload = resp.json()["book"], resp.json()["upload"]
    assert (await put_upload(upload, data)).status_code == 200
    resp = await client.post(f"/books/{book['id']}/uploaded")
    assert_error(resp, 422, "upload_invalid")
    assert "not a PDF" in resp.json()["error"]["message"]
    assert not minio_storage.exists(f"books/{book['id']}/source.pdf")


async def test_init_formats(client: httpx.AsyncClient) -> None:
    async def init(filename: str, content_type: str | None = None) -> httpx.Response:
        body = {"sha256": uuid.uuid4().hex * 2, "filename": filename, "size_bytes": 10}
        if content_type:
            body["content_type"] = content_type
        return await client.post("/books/init", json=body)

    assert (await init("a.PDF")).json()["book"]["format"] == "pdf"
    assert (await init("b.txt")).json()["book"]["format"] == "txt"
    assert (await init("c", "application/pdf; charset=binary")).json()["book"]["format"] == "pdf"
    assert (await init("d.txt", "application/pdf")).json()["book"]["format"] == "txt"
    assert_error(await init("e", "image/png"), 415, "unsupported_format")
    assert_error(await init("f.docx"), 415, "unsupported_format")


# ---- ISBN suggestions --------------------------------------------------------------------------


@pytest.fixture
def open_library(app: FastAPI) -> Iterator[list[str]]:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == f"/isbn/{ISBN13}.json":
            return httpx.Response(
                200,
                json={
                    "title": "Wuthering Heights",
                    "authors": [{"key": "/authors/OL1A"}],
                    "publish_date": "1847",
                    "languages": [{"key": "/languages/eng"}],
                },
            )
        if request.url.path == "/authors/OL1A.json":
            return httpx.Response(200, json={"name": "Emily Brontë"})
        return httpx.Response(404)

    clear_shared_cache()
    app.dependency_overrides[get_isbn_transport] = lambda: httpx.MockTransport(handler)
    yield calls
    clear_shared_cache()


async def test_isbn_suggestions_never_change_the_book(
    client: httpx.AsyncClient,
    db_sessionmaker: SM,
    minio_storage: Storage,
    open_library: list[str],
) -> None:
    data = pdf_with_outline()
    started = await upload_and_parse(client, db_sessionmaker, minio_storage, data, "isbn.pdf")
    book_id = started["book"]["id"]

    missing = await client.get(f"/books/{book_id}/isbn-suggestions")
    assert_error(missing, 422, "isbn_missing")
    bad = await client.get(f"/books/{book_id}/isbn-suggestions", params={"isbn": "123"})
    assert_error(bad, 422, "invalid_isbn")

    async with session_scope(db_sessionmaker) as s:
        await s.execute(update(Book).where(Book.id == uuid.UUID(book_id)).values(isbn="0306406152"))
    resp = await client.get(f"/books/{book_id}/isbn-suggestions")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["isbn"] == ISBN13 and body["source"] == "openlibrary"
    suggestion = body["suggestion"]
    assert suggestion["title"] == "Wuthering Heights"
    assert suggestion["authors"] == ["Emily Brontë"]
    assert suggestion["published_year"] == 1847 and suggestion["language"] == "en"

    # Suggest-only: the book keeps its own metadata until the app PATCHes it.
    detail = (await client.get(f"/books/{book_id}")).json()
    assert detail["title"] == "Sách PDF" and detail["authors"] == []

    # Applying a suggestion through the existing PATCH works with the same field names.
    patch = {k: suggestion[k] for k in ("title", "authors", "published_year")}
    assert (await client.patch(f"/books/{book_id}", json=patch)).status_code == 200

    unknown = await client.get(
        f"/books/{book_id}/isbn-suggestions", params={"isbn": "978-1-234-56789-7"}
    )
    assert unknown.status_code == 200 and unknown.json()["suggestion"] is None
    before = len(open_library)
    await client.get(f"/books/{book_id}/isbn-suggestions")  # cached
    assert len(open_library) == before


async def test_isbn_lookup_disabled_and_unreachable(
    app: FastAPI,
    client: httpx.AsyncClient,
    db_sessionmaker: SM,
    minio_storage: Storage,
    settings: Settings,
) -> None:
    data = pdf_with_outline()
    started = await upload_and_parse(client, db_sessionmaker, minio_storage, data, "off.pdf")
    url = f"/books/{started['book']['id']}/isbn-suggestions"
    clear_shared_cache()

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    app.dependency_overrides[get_isbn_transport] = lambda: httpx.MockTransport(down)
    assert_error(await client.get(url, params={"isbn": ISBN13}), 503, "isbn_lookup_unavailable")
    settings.isbn_lookup_base_url = ""
    assert_error(await client.get(url, params={"isbn": ISBN13}), 503, "isbn_lookup_disabled")
    clear_shared_cache()
