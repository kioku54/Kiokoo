"""Presigned URLs, the upload flow and covers, against a real MinIO.

A presigned URL is a bearer credential for one object, one method, one hour: it must not be
bent to another key, method, sub-resource or response type, and must die when it expires.
"""

import asyncio
import io
import time
import uuid
from collections.abc import Callable
from urllib.parse import urlsplit, urlunsplit

import httpx
import pytest
from sqlalchemy import update

from app.core.db import session_scope
from app.core.storage import Storage
from app.models import BookStatus, ChapterAudio, ChapterAudioStatus
from tests.factories import make_book
from tests.integration.api.helpers import SM, init_upload, put_upload, sha256_b64
from tests.integration.books.helpers import run_parse
from tests.security import epubs

pytestmark = [pytest.mark.integration, pytest.mark.security]


def _key(name: str) -> str:
    return f"security/{uuid.uuid4().hex}/{name}"


def _with_path(url: str, path: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


# ---- presigned PUT ---------------------------------------------------------------------------


def test_presigned_put_is_bound_to_key_body_type_and_time(minio_storage: Storage) -> None:
    key = _key("source.epub")
    body = b"PK\x03\x04 the real file"
    checksum = sha256_b64(body)
    url = minio_storage.presign_put(
        key, expires=60, content_type="application/epub+zip", checksum_sha256_b64=checksum
    )
    headers = {"Content-Type": "application/epub+zip", "x-amz-checksum-sha256": checksum}
    bucket = minio_storage.bucket
    attempts = {
        "other key": (_with_path(url, f"/{bucket}/{_key('x.epub')}"), body, headers),
        "other bucket": (_with_path(url, f"/other{bucket}/{key}"), body, headers),
        "path traversal": (_with_path(url, f"/{bucket}/{key}/../../evil"), body, headers),
        "bucket root": (_with_path(url, f"/{bucket}/"), body, headers),
        "no checksum header": (url, body, {"Content-Type": "application/epub+zip"}),
        "other body": (url, body + b"!", headers),
        "spoofed content-type": (url, body, {**headers, "Content-Type": "text/html"}),
        "acl sub-resource": (url + "&acl=", body, headers),
        "tagging": (url + "&tagging=", body, headers),
    }
    for name, (target, data, hdrs) in attempts.items():
        resp = httpx.put(target, content=data, headers=hdrs)
        assert resp.status_code in (400, 403), (name, resp.status_code, resp.text)
    assert not minio_storage.exists(key)
    resp = httpx.post(url, content=body, headers=headers)  # POST policy / multipart
    assert resp.status_code in (400, 403, 405)
    resp = httpx.delete(url)
    assert resp.status_code in (400, 403, 405)

    assert httpx.put(url, content=body, headers=headers).status_code == 200
    assert minio_storage.get_bytes(key) == body


def test_presigned_put_cannot_be_used_after_expiry(minio_storage: Storage) -> None:
    key = _key("late.epub")
    body = b"PK\x03\x04 late"
    checksum = sha256_b64(body)
    url = minio_storage.presign_put(key, expires=1, checksum_sha256_b64=checksum)
    time.sleep(2.5)
    resp = httpx.put(url, content=body, headers={"x-amz-checksum-sha256": checksum})
    assert resp.status_code == 403, resp.text
    assert not minio_storage.exists(key)


# ---- presigned GET ---------------------------------------------------------------------------


def test_presigned_get_is_scoped_to_one_object_and_method(minio_storage: Storage) -> None:
    key = _key("audio.m4a")
    neighbour = key.rsplit("/", 1)[0] + "/other.m4a"
    minio_storage.put_bytes(key, b"audio", "audio/mp4")
    minio_storage.put_bytes(neighbour, b"secret neighbour", "audio/mp4")
    url = minio_storage.presign_get(key, expires=60)
    bucket = minio_storage.bucket

    assert httpx.get(url).content == b"audio"
    attempts = {
        "neighbour": httpx.get(_with_path(url, f"/{bucket}/{neighbour}")),
        "bucket listing": httpx.get(_with_path(url, f"/{bucket}/")),
        "list-type": httpx.get(_with_path(url, f"/{bucket}/") + "&list-type=2"),
        "prefix listing": httpx.get(url + "&list-type=2&prefix=security/"),
        "html override": httpx.get(url + "&response-content-type=text/html"),
        "disposition": httpx.get(url + "&response-content-disposition=inline"),
        "acl": httpx.get(url + "&acl="),
        "put with GET url": httpx.put(url, content=b"overwrite"),
        "delete with GET url": httpx.delete(url),
        "unsigned": httpx.get(url.split("?")[0]),
    }
    for name, resp in attempts.items():
        assert resp.status_code in (400, 403, 405), (name, resp.status_code)
        assert b"secret neighbour" not in resp.content
    assert minio_storage.get_bytes(key) == b"audio"


def test_presigned_get_expires(minio_storage: Storage) -> None:
    key = _key("short.m4a")
    minio_storage.put_bytes(key, b"x")
    url = minio_storage.presign_get(key, expires=1)
    time.sleep(2.5)
    assert httpx.get(url).status_code == 403


# ---- the upload flow -------------------------------------------------------------------------


async def test_uploaded_rejects_an_object_without_the_signed_checksum(
    client: httpx.AsyncClient, minio_storage: Storage
) -> None:
    """An object written some other way (no checksum) than the presigned PUT is refused."""
    data = epubs.one_chapter(epubs.xhtml("<p>Nội dung.</p>"))
    init = (await init_upload(client, data)).json()
    key = f"books/{init['book']['id']}/source.epub"
    await asyncio.to_thread(minio_storage.put_bytes, key, data, "application/epub+zip")
    resp = await client.post(f"/books/{init['book']['id']}/uploaded")
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "upload_invalid"
    assert not minio_storage.exists(key)


async def test_zip_that_is_not_an_epub_ends_as_a_failed_book(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
) -> None:
    data = epubs.too_many_entries(3)  # a ZIP (magic bytes pass), but no EPUB inside
    init = (await init_upload(client, data)).json()
    assert (await put_upload(init["upload"], data)).status_code == 200
    book_id = init["book"]["id"]
    assert (await client.post(f"/books/{book_id}/uploaded")).status_code == 200
    await run_parse(db_sessionmaker, minio_storage, uuid.UUID(book_id))
    book = (await client.get(f"/books/{book_id}")).json()
    assert book["status"] == BookStatus.FAILED


@pytest.mark.parametrize(
    "build",
    [
        lambda: epubs.deep_nesting(5_000),
        lambda: epubs.toc_entries(300, same_target=True, paragraph="<p>x</p>" * 50_000),
        lambda: epubs.many_small_paragraphs(1_000_000),
        lambda: epubs.bad_encodings(),
        lambda: epubs.with_cover(epubs.png_bomb(13_000, 13_000)),
    ],
    ids=["deep-nesting", "toc-amplification", "element-bomb", "bad-encodings", "cover-bomb"],
)
async def test_hostile_epubs_end_cleanly_in_the_worker(
    client: httpx.AsyncClient,
    db_sessionmaker: SM,
    minio_storage: Storage,
    build: Callable[[], bytes],
) -> None:
    """Through the real upload flow and parse_book handler: the book ends ``review`` or
    ``failed`` with a readable reason, the job is not left running, the worker survives."""
    data = build()
    init = (await init_upload(client, data, filename="hostile.epub")).json()
    assert (await put_upload(init["upload"], data)).status_code == 200
    book_id = init["book"]["id"]
    assert (await client.post(f"/books/{book_id}/uploaded")).status_code == 200
    status = await run_parse(db_sessionmaker, minio_storage, uuid.UUID(book_id))
    book = (await client.get(f"/books/{book_id}")).json()
    assert book["status"] in (BookStatus.REVIEW, BookStatus.FAILED), (status, book["status"])
    assert "\x00" not in book["title"]


# ---- chapter audio ---------------------------------------------------------------------------


async def test_audio_urls_only_for_done_chapters_of_that_render(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
) -> None:
    a = await make_book(db_sessionmaker, chapters=[["a"]])
    b = await make_book(db_sessionmaker, chapters=[["b"]])
    a_chapter, b_chapter = a.chapter_ids[0], b.chapter_ids[0]
    async with session_scope(db_sessionmaker) as s:
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.chapter_id == b_chapter)
            .values(
                status=ChapterAudioStatus.DONE,
                audio_key=f"audio/{b.book_id}/x.m4a",
                timings_key=f"audio/{b.book_id}/x.timings.json",
                chapter_key="f" * 64,
            )
        )
    probes = [
        (a.render_id, b_chapter, 404),  # another book's chapter through this render
        (b.render_id, a_chapter, 404),
        (a.render_id, a_chapter, 409),  # not rendered yet
        (uuid.uuid4(), b_chapter, 404),
        (b.render_id, uuid.uuid4(), 404),
    ]
    for render_id, chapter_id, expected in probes:
        resp = await client.get(f"/renders/{render_id}/chapters/{chapter_id}/audio")
        assert resp.status_code == expected, (render_id, chapter_id, resp.text)
        assert "X-Amz-Signature" not in resp.text
    resp = await client.get(f"/renders/{b.render_id}/chapters/{b_chapter}/audio")
    assert resp.status_code == 200
    for url in (resp.json()["audio_url"], resp.json()["timings_url"]):
        assert urlsplit(url).path.startswith(f"/{minio_storage.bucket}/audio/{b.book_id}/")


# ---- covers ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "data", "content_type"),
    [
        ("c.svg", epubs.SVG_WITH_SCRIPT, "image/svg+xml"),
        ("c.html", b"<html><script>alert(1)</script></html>", "image/png"),
        ("c.png", epubs.png_bomb(13_000, 13_000), "image/png"),
        ("c.png", epubs.png_bomb(20_000, 20_000), "image/png"),
        ("c.epub", epubs.too_many_entries(2), "image/jpeg"),
        ("c.gif", epubs.GIF_HTML_POLYGLOT, "image/gif"),
    ],
    ids=["svg-script", "html", "bomb-13k", "bomb-20k", "zip", "gif-html-polyglot"],
)
async def test_cover_upload_never_stores_active_content(
    client: httpx.AsyncClient,
    db_sessionmaker: SM,
    minio_storage: Storage,
    name: str,
    data: bytes,
    content_type: str,
) -> None:
    refs = await make_book(db_sessionmaker, with_render=False, status=BookStatus.REVIEW)
    resp = await client.put(
        f"/books/{refs.book_id}/cover", files={"file": (name, data, content_type)}
    )
    if resp.status_code == 422:
        assert resp.json()["error"]["code"] == "invalid_image"
        return
    assert resp.status_code == 200, resp.text
    async with httpx.AsyncClient() as http:
        served = await http.get(resp.json()["cover_url"])
    assert served.headers["content-type"] == "image/jpeg"
    assert served.content.startswith(b"\xff\xd8")
    assert b"<script" not in served.content
    from PIL import Image

    with Image.open(io.BytesIO(served.content)) as img:
        assert img.format == "JPEG" and max(img.size) <= 1200
