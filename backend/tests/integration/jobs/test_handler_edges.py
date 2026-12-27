"""Error and edge paths of the job handlers, called directly on a claimed job (no worker):
bad payloads are permanent failures, races resolve without corrupting state, cooperative
stops requeue the job."""

import asyncio
import uuid
from typing import Any

import pytest

from app.core.config import Settings
from app.core.db import session_scope
from app.core.events import EventType
from app.core.storage import Storage
from app.dispatch.client import EndpointUnavailable, InProcessClient
from app.dispatch.dispatcher import override_endpoint_client
from app.jobs import queue
from app.jobs.handlers import delete_objects as delete_mod
from app.jobs.handlers import parse_book as parse_mod
from app.jobs.handlers.voice_preview import voice_preview
from app.jobs.queue import PermanentJobError
from app.jobs.registry import JobContext
from app.models import Book, BookFormat, BookStatus, Job, JobKind, JobStatus, Voice, VoiceKind
from app.tts.fake import FakeEngine
from app.tts.handler import SynthHandler
from app.tts.protocol import SynthRequest, SynthResponse
from tests.fixtures.build_epubs import epub2_ncx
from tests.integration.books.helpers import collect_events, create_uploaded_book

from .helpers import add_job, get_job
from .test_worker import SM

pytestmark = pytest.mark.integration


async def claimed(sm: SM, kind: JobKind, payload: dict[str, Any]) -> Job:
    await add_job(sm, kind, payload=payload)
    job = await queue.claim(sm, (kind,), "test")
    assert job is not None
    return job


def ctx_for(job: Job, sm: SM, storage: Storage | None = None, **settings: Any) -> JobContext:
    return JobContext(
        job=job,
        sessionmaker=sm,
        storage=storage,  # type: ignore[arg-type]
        settings=Settings(**settings),
    )


# ---- parse_book -------------------------------------------------------------------------


@pytest.mark.parametrize("payload", [{}, {"book_id": "not-a-uuid"}, {"book_id": 12}])
async def test_parse_book_rejects_bad_payload(db_sessionmaker: SM, payload: dict[str, Any]):
    job = await claimed(db_sessionmaker, JobKind.PARSE_BOOK, payload)
    with pytest.raises(PermanentJobError, match="book_id"):
        await parse_mod.parse_book(ctx_for(job, db_sessionmaker))
    # The final-failure hook ignores such a job instead of crashing.
    await parse_mod.mark_book_failed(job, db_sessionmaker, PermanentJobError("x"))


async def test_parse_book_skips_unknown_or_already_parsed_books(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    for book_id in (uuid.uuid4(), await create_uploaded_book(sm, minio_storage, epub2_ncx())):
        async with session_scope(sm) as s:
            book = await s.get(Book, book_id)
            if book is not None:
                book.status = BookStatus.REVIEW
        job = await claimed(sm, JobKind.PARSE_BOOK, {"book_id": str(book_id)})
        await parse_mod.parse_book(ctx_for(job, sm, minio_storage))  # no error, nothing done
        assert (await get_job(sm, job.id)).status is JobStatus.RUNNING  # runtime finishes it


async def test_parse_book_corrupt_epub_is_permanent(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    # A zip that sniffs as EPUB but has no container.xml: IngestError → PermanentJobError.
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("OEBPS/nothing.txt", "no container")
    book_id = await create_uploaded_book(sm, minio_storage, buf.getvalue())
    job = await claimed(sm, JobKind.PARSE_BOOK, {"book_id": str(book_id)})
    with pytest.raises(PermanentJobError):
        await parse_mod.parse_book(ctx_for(job, sm, minio_storage))


async def test_parse_book_loses_race_to_a_concurrent_run(
    db_sessionmaker: SM, minio_storage: Storage, monkeypatch: pytest.MonkeyPatch
):
    """The book left ``uploaded`` while the EPUB was being parsed: the result is dropped."""
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, epub2_ncx())
    job = await claimed(sm, JobKind.PARSE_BOOK, {"book_id": str(book_id)})
    real_parse = parse_mod._parse

    def parse_then_race(data: bytes, sha: str, fmt: BookFormat, title: str) -> Any:
        result = real_parse(data, sha, fmt, title)
        asyncio.run_coroutine_threadsafe(_fail_book(sm, book_id), loop).result(5)
        return result

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(parse_mod, "_parse", parse_then_race)
    await parse_mod.parse_book(ctx_for(job, sm, minio_storage))
    async with sm() as s:
        book = await s.get(Book, book_id)
        assert book is not None and book.status is BookStatus.FAILED
        assert book.metadata_extracted is None  # nothing from the dropped run was written


async def _fail_book(sm: SM, book_id: uuid.UUID) -> None:
    async with session_scope(sm) as s:
        book = await s.get(Book, book_id)
        assert book is not None
        book.status = BookStatus.FAILED


async def test_mark_book_failed_ignores_a_book_that_moved_on(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
):
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, epub2_ncx())
    async with session_scope(sm) as s:
        book = await s.get(Book, book_id)
        assert book is not None
        book.status = BookStatus.REVIEW  # parsed meanwhile
    job = await claimed(sm, JobKind.PARSE_BOOK, {"book_id": str(book_id)})
    async with collect_events(migrated_db_url) as events:
        await parse_mod.mark_book_failed(job, sm, RuntimeError("late failure"))
    async with sm() as s:
        assert (await s.get(Book, book_id)).status is BookStatus.REVIEW  # type: ignore[union-attr]
    assert events == []  # no book_failed


async def test_mark_book_failed_hides_transient_error_text(
    db_sessionmaker: SM, minio_storage: Storage, migrated_db_url: str
):
    sm = db_sessionmaker
    book_id = await create_uploaded_book(sm, minio_storage, epub2_ncx())
    job = await claimed(sm, JobKind.PARSE_BOOK, {"book_id": str(book_id)})
    async with collect_events(migrated_db_url) as events:
        await parse_mod.mark_book_failed(job, sm, ConnectionError("password=hunter2 at 10.0.0.5"))
    [event] = events
    assert event.type is EventType.BOOK_FAILED
    assert event.data == {
        "book_id": str(book_id),
        "reason": parse_mod.TRANSIENT_REASON,
        "code": "parse_failed",
    }


# ---- delete_objects ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"prefixes": []},
        {"prefixes": "books/x/"},
        {"prefixes": [1]},
        {"prefixes": ["/"]},
        {"prefixes": ["books/x"]},  # would also match books/x1…
        {"keys": ["books/x/"]},
        {"keys": [""]},
        {"keys": ["ok"], "prefixes": ["bad"]},
    ],
)
def test_delete_objects_payload_validation(payload: dict[str, Any]) -> None:
    with pytest.raises(PermanentJobError):
        delete_mod.parse_prefixes(payload)
        delete_mod.parse_keys(payload)


async def test_delete_objects_stops_between_prefixes(db_sessionmaker: SM, minio_storage: Storage):
    sm = db_sessionmaker
    for key in ("t-del/a/1", "t-del/b/1"):
        await asyncio.to_thread(minio_storage.put_bytes, key, b"x", "application/octet-stream")
    job = await claimed(sm, JobKind.DELETE_OBJECTS, {"prefixes": ["t-del/a/", "t-del/b/"]})
    ctx = ctx_for(job, sm, minio_storage)
    ctx.shutdown.set()  # shutting down before the first prefix
    await delete_mod.delete_objects(ctx)
    assert minio_storage.exists("t-del/a/1") and minio_storage.exists("t-del/b/1")
    assert (await get_job(sm, job.id)).status is JobStatus.QUEUED  # the next run finishes

    job = await queue.claim(sm, (JobKind.DELETE_OBJECTS,), "test")
    assert job is not None
    await delete_mod.delete_objects(ctx_for(job, sm, minio_storage))
    assert not minio_storage.exists("t-del/a/1") and not minio_storage.exists("t-del/b/1")


# ---- voice_preview ----------------------------------------------------------------------


async def _voice(sm: SM, *, engine: str = "fake", params: dict[str, Any] | None = None):
    async with session_scope(sm) as s:
        voice = Voice(name="v", kind=VoiceKind.PRESET, engine=engine, params=params or {})
        s.add(voice)
        await s.flush()
        return voice.id


@pytest.mark.parametrize("payload", [{}, {"voice_id": "nope"}])
async def test_voice_preview_bad_payload(db_sessionmaker: SM, payload: dict[str, Any]):
    job = await claimed(db_sessionmaker, JobKind.VOICE_PREVIEW, payload)
    with pytest.raises(PermanentJobError, match="voice_id"):
        await voice_preview(ctx_for(job, db_sessionmaker))


async def test_voice_preview_unconfigured_engine(db_sessionmaker: SM):
    voice_id = await _voice(db_sessionmaker, engine="no-such-engine")
    job = await claimed(db_sessionmaker, JobKind.VOICE_PREVIEW, {"voice_id": str(voice_id)})
    with pytest.raises(PermanentJobError, match="engine version"):
        await voice_preview(ctx_for(job, db_sessionmaker))


async def test_voice_preview_engine_failure_is_retryable(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    voice_id = await _voice(sm, params={"fail_if_contains": "Xin"})
    job = await claimed(sm, JobKind.VOICE_PREVIEW, {"voice_id": str(voice_id)})
    ctx = ctx_for(job, sm, minio_storage)
    client = InProcessClient(SynthHandler(FakeEngine()))
    with override_endpoint_client(client), pytest.raises(RuntimeError, match="preview failed"):
        await voice_preview(ctx)  # a plain error: the runtime retries it with backoff


class DownEndpoint:
    calls = 0

    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse:  # noqa: ASYNC109
        self.calls += 1
        raise EndpointUnavailable("no GPU available")

    async def aclose(self) -> None:
        pass


async def test_voice_preview_shutdown_while_waiting_for_gpu_requeues(
    db_sessionmaker: SM, minio_storage: Storage
):
    sm = db_sessionmaker
    voice_id = await _voice(sm)
    job = await claimed(sm, JobKind.VOICE_PREVIEW, {"voice_id": str(voice_id)})
    ctx = ctx_for(job, sm, minio_storage, tts_backoff_min_s=0.01)
    ctx.shutdown.set()
    down = DownEndpoint()
    with override_endpoint_client(down):
        await voice_preview(ctx)
    assert down.calls == 1
    assert (await get_job(sm, job.id)).status is JobStatus.QUEUED
    assert not minio_storage.exists(f"voices/{voice_id}/")
