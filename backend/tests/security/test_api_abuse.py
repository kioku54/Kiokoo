"""API input abuse: mass assignment, out-of-range numbers, oversized strings, unicode tricks in
lexicon terms, and error responses / logs that must not leak internals or credentials."""

import uuid

import httpx
import pytest
import structlog
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.core.storage import Storage
from app.main import API_PREFIX
from app.models import Book, BookStatus, Chapter
from app.textnorm.lexicon import Lexicon
from tests.integration.api.conftest import PASSWORD, USERNAME
from tests.integration.api.helpers import make_voice, parsed_book

pytestmark = [pytest.mark.integration, pytest.mark.security]

SM = async_sessionmaker[AsyncSession]


@pytest.fixture
async def book_id(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage
) -> uuid.UUID:
    return await parsed_book(db_sessionmaker, minio_storage)


async def first_chapter(sm: SM, book_id: uuid.UUID) -> uuid.UUID:
    async with sm() as s:
        chapter_id = await s.scalar(
            select(Chapter.id).where(Chapter.book_id == book_id).order_by(Chapter.idx).limit(1)
        )
    assert chapter_id is not None
    return chapter_id


JSON = {"Content-Type": "application/json"}


# ---- Mass assignment -------------------------------------------------------------------------


async def test_patch_book_ignores_fields_that_are_not_editable(
    client: httpx.AsyncClient, db_sessionmaker: SM, book_id: uuid.UUID
) -> None:
    async with db_sessionmaker() as s:
        before = await s.get(Book, book_id)
    assert before is not None
    evil = {
        "title": "Tên mới",
        "id": str(uuid.uuid4()),
        "status": "ready",
        "source_key": "books/other/source.epub",
        "source_sha": "0" * 64,
        "cover_key": "books/other/cover.jpg",
        "size_bytes": 1,
        "metadata_confirmed_at": "2020-01-01T00:00:00Z",
        "created_at": "2020-01-01T00:00:00Z",
        "__class__": "x",
        "metadata_extracted": {"title": "x"},
    }
    resp = await client.patch(f"/books/{book_id}", json=evil)
    assert resp.status_code in (200, 422), resp.text
    async with db_sessionmaker() as s:
        after = await s.get(Book, book_id)
    assert after is not None
    assert after.id == book_id
    assert after.status == BookStatus.REVIEW
    assert (after.source_key, after.source_sha, after.cover_key, after.size_bytes) == (
        before.source_key,
        before.source_sha,
        before.cover_key,
        before.size_bytes,
    )
    assert after.metadata_confirmed_at is None
    assert after.metadata_extracted == before.metadata_extracted


async def test_patch_render_cannot_change_anything_but_is_default(
    client: httpx.AsyncClient,
) -> None:
    resp = await client.patch(
        f"/renders/{uuid.uuid4()}", json={"is_default": True, "book_id": str(uuid.uuid4())}
    )
    assert resp.status_code == 404


# ---- Numbers ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        '{"series_index": NaN}',
        '{"series_index": Infinity}',
        '{"series_index": -Infinity}',
        '{"series_index": 1e400}',
        '{"published_year": -1}',
        '{"published_year": 100000}',
        '{"published_year": 99999999999999999999999999}',
        '{"title": ""}',
        '{"title": null}',
        '{"authors": null}',
        '{"authors": "not a list"}',
        '{"tags": [1, 2]}',
    ],
)
async def test_patch_book_rejects_out_of_range_numbers_and_bad_types(
    client: httpx.AsyncClient, book_id: uuid.UUID, body: str
) -> None:
    resp = await client.patch(f"/books/{book_id}", content=body, headers=JSON)
    assert resp.status_code == 422, (body, resp.status_code, resp.text)
    assert resp.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "position_ms", [-1, 2**31, 2**63, 10**30], ids=["negative", "int32", "int64", "huge"]
)
async def test_progress_and_bookmarks_reject_out_of_range_positions(
    client: httpx.AsyncClient, db_sessionmaker: SM, book_id: uuid.UUID, position_ms: int
) -> None:
    chapter_id = await first_chapter(db_sessionmaker, book_id)
    voice_id = await make_voice(db_sessionmaker)
    confirm = await client.post(f"/books/{book_id}/confirm", json={"voice_id": str(voice_id)})
    assert confirm.status_code == 200, confirm.text
    progress = await client.put(
        f"/books/{book_id}/progress",
        json={
            "render_id": confirm.json()["render_id"],
            "chapter_id": str(chapter_id),
            "position_ms": position_ms,
            "updated_at": "2026-01-01T00:00:00Z",
        },
    )
    assert progress.status_code == 422, progress.text
    bookmark = await client.post(
        "/bookmarks",
        json={"chapter_id": str(chapter_id), "position_ms": position_ms},
    )
    assert bookmark.status_code == 422, bookmark.text


@pytest.mark.parametrize("size_bytes", [0, -1, 2**63, 10**30])
async def test_book_init_rejects_bad_sizes(client: httpx.AsyncClient, size_bytes: int) -> None:
    resp = await client.post(
        "/books/init", json={"sha256": "a" * 64, "filename": "x.epub", "size_bytes": size_bytes}
    )
    assert resp.status_code in (413, 422), resp.text


# ---- Strings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"title": "x" * 501},
        {"authors": ["x" * 501]},
        {"authors": ["a"] * 51},
        {"tags": ["x" * 501]},
        {"tags": ["t"] * 101},
        {"description": "x" * 20_001},
        {"language": "x" * 36},
        {"isbn": "9" * 33},
    ],
    ids=[
        "title",
        "author-item",
        "authors-count",
        "tag-item",
        "tags-count",
        "description",
        "language",
        "isbn",
    ],
)
async def test_patch_book_rejects_oversized_strings(
    client: httpx.AsyncClient, book_id: uuid.UUID, body: dict[str, object]
) -> None:
    resp = await client.patch(f"/books/{book_id}", json=body)
    assert resp.status_code == 422, (list(body), resp.status_code)


@pytest.mark.parametrize(
    "body",
    [
        {"username": "x" * 129, "password": "p"},
        {"username": "u", "password": "p" * 1025},
        {"username": "u", "password": "p", "totp": "1" * 17},
        {"username": "u", "password": "p", "device_name": "d" * 129},
    ],
)
async def test_login_rejects_oversized_fields_before_hashing(
    anon: httpx.AsyncClient, body: dict[str, str]
) -> None:
    resp = await anon.post("/auth/login", json=body)
    assert resp.status_code == 422


async def test_voice_params_cannot_be_used_to_store_huge_or_deep_json(
    client: httpx.AsyncClient,
) -> None:
    deep = '{"name": "v", "engine": "fake", "params": ' + "[" * 100_000 + "]" * 100_000 + "}"
    resp = await client.post("/voices", content=deep, headers=JSON)
    assert resp.status_code in (400, 413, 422), resp.status_code
    assert "Traceback" not in resp.text
    resp = await client.post("/voices", json={"name": "v", "engine": "nope", "params": {"x": "y"}})
    assert resp.status_code in (404, 409, 422), resp.text


# ---- Lexicon unicode tricks ------------------------------------------------------------------


@pytest.mark.parametrize(
    "term",
    [
        "\u202eAI",  # right-to-left override
        "A\u200bI",  # zero-width space
        "A\u0301",  # combining accent
        "(a+)+$",  # regex metacharacters must be literal
        ".*",
        "\\",
        "<script>",
        "AI\x00",
        "𝔄𝔍",  # mathematical letters (NFKC would fold them)
    ],
)
async def test_lexicon_terms_with_unicode_tricks_are_safe(
    client: httpx.AsyncClient, term: str
) -> None:
    resp = await client.put("/lexicon", json={"entries": [{"term": term, "spoken": "ây ai"}]})
    assert resp.status_code in (200, 422), resp.text
    if resp.status_code == 200:
        listed = (await client.get("/lexicon")).json()
        assert len(listed["entries"]) <= 1


def test_lexicon_terms_are_matched_literally_in_linear_time() -> None:
    import time

    lex = Lexicon([("(a+)+$", "X"), (".*", "Y"), ("a" * 100, "Z")])
    text = "a" * 50_000 + "!"
    start = time.perf_counter()
    out = lex.apply(text)
    assert time.perf_counter() - start < 1.0
    assert "X" not in out and "Y" not in out


async def test_lexicon_rejects_nfc_duplicates_and_too_many_entries(
    client: httpx.AsyncClient,
) -> None:
    nfc, nfd = "Hu\u1ebf", "Hue\u0302\u0301"
    resp = await client.put(
        "/lexicon", json={"entries": [{"term": nfc, "spoken": "a"}, {"term": nfd, "spoken": "b"}]}
    )
    assert resp.status_code == 422
    many = [{"term": f"t{i}", "spoken": "x"} for i in range(2_001)]
    assert (await client.put("/lexicon", json={"entries": many})).status_code == 422


# ---- Errors and logs -------------------------------------------------------------------------


SECRET_MARKERS = (
    "Traceback",
    "sqlalchemy",
    "psycopg",
    "SELECT ",
    "X-Amz-Signature",
    "X-Amz-Credential",
    "minioadmin",
    "test-jwt-secret",
    PASSWORD,
)


async def test_error_responses_do_not_leak_internals(
    app: FastAPI, client: httpx.AsyncClient, book_id: uuid.UUID
) -> None:
    probes = [
        ("GET", f"/books/{uuid.uuid4()}", None),
        ("GET", "/books/not-a-uuid", None),
        ("GET", "/books/../../etc/passwd", None),
        ("PATCH", f"/books/{book_id}", "{not json"),
        ("PATCH", f"/books/{book_id}", '{"title": "' + "x" * 600 + '"}'),
        ("POST", "/books/init", '{"sha256": "zz", "filename": "a.exe", "size_bytes": 1}'),
        (
            "POST",
            f"/books/{book_id}/confirm",
            '{"voice_id": "00000000-0000-0000-0000-000000000000"}',
        ),
        ("DELETE", "/auth/login", None),
        ("GET", "/books?q=" + "%27%22%3B--" * 10, None),
    ]
    for method, path, body in probes:
        resp = await client.request(
            method, path, content=body, headers={"Content-Type": "application/json"}
        )
        assert resp.status_code < 500, (method, path, resp.status_code, resp.text)
        for marker in SECRET_MARKERS:
            assert marker not in resp.text, (method, path, marker)
        assert resp.headers["content-type"].startswith("application/json"), path
        if not resp.is_success:
            assert set(resp.json()) == {"error"}


async def test_unhandled_exception_returns_generic_500(app: FastAPI, db_sessionmaker: SM) -> None:
    secret = "postgresql://kioku:SuperSecretPassword@db/x"

    def broken() -> SM:
        raise RuntimeError(f"connection failed: {secret}")

    app.dependency_overrides[get_session_factory] = broken
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url=f"http://t{API_PREFIX}") as c:
        resp = await c.post("/auth/login", json={"username": "u", "password": "p"})
    assert resp.status_code == 500
    assert secret not in resp.text
    assert "Traceback" not in resp.text
    assert "RuntimeError" not in resp.text


async def test_logs_never_contain_passwords_tokens_or_presigned_urls(
    anon: httpx.AsyncClient,
    db_sessionmaker: SM,
    minio_storage: Storage,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """structlog loggers are cached on first use with whatever stream stdout was then, so
    capture at the PrintLogger class: every rendered event goes through ``msg``."""
    rendered: list[str] = []
    original = structlog.PrintLogger.msg

    def capture(self: structlog.PrintLogger, message: str) -> None:
        rendered.append(message)
        original(self, message)

    for name in ("msg", "log", "debug", "info", "warn", "warning", "error", "exception"):
        monkeypatch.setattr(structlog.PrintLogger, name, capture)
    from tests.security.test_auth_abuse import make_user

    await make_user(db_sessionmaker)
    await anon.post("/auth/login", json={"username": USERNAME, "password": "wrong-password-xyz"})
    pair = (
        await anon.post("/auth/login", json={"username": USERNAME, "password": PASSWORD})
    ).json()
    anon.headers["Authorization"] = f"Bearer {pair['access_token']}"
    init = await anon.post(
        "/books/init", json={"sha256": "b" * 64, "filename": "x.epub", "size_bytes": 10}
    )
    assert init.status_code == 201
    presigned = init.json()["upload"]["url"]
    await anon.patch(f"/books/{init.json()['book']['id']}", json={"title": "bad\u0000title"})
    rotated = await anon.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    await anon.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})  # reuse

    logs = "\n".join([*rendered, caplog.text])
    for event in ("login_failed", "refresh_token_reuse_detected", "api.data_error"):
        assert event in logs
    for secret in (
        PASSWORD,
        "wrong-password-xyz",
        pair["access_token"],
        pair["refresh_token"],
        pair["refresh_token"].split(".")[1],
        rotated.json()["refresh_token"].split(".")[1],
        presigned.split("?")[1],
        "X-Amz-Signature",
    ):
        assert secret not in logs
