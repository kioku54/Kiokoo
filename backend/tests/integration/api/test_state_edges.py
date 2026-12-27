"""Cross-module invariant: every status change of ``books``, ``chapter_audio`` and ``jobs``
that the running system commits follows an edge of ``app.core.states``.

A test-only Postgres trigger records every committed status change (and the status of every
inserted row), whatever code path wrote it: ``transition``, ``bulk_transition``, raw bulk
``UPDATE``s or ORM attribute writes. The test then drives the real system (API + embedded
workers + in-process fake TTS) through the whole lifecycle — upload, parse, review edits,
confirm, pause/resume, render, lexicon edit (stale → re-render), a second voice, cancel,
retry, prioritize, a failing parse with retry, delete — and checks every recorded edge.
"""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.states import BOOK, CHAPTER_AUDIO, JOB, StateMachine
from app.core.storage import Storage
from app.dispatch.client import InProcessClient
from app.dispatch.dispatcher import override_endpoint_client
from app.jobs.registry import FINAL_FAILURE_HOOKS, load_handlers
from app.jobs.worker import ROLE_KINDS, Role, Worker
from app.models import (
    Book,
    BookStatus,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
)
from app.tts.fake import FakeEngine
from app.tts.handler import SynthHandler
from tests.fixtures.build_epubs import epub2_ncx
from tests.integration.books.helpers import fast_settings
from tests.integration.jobs.helpers import wait_until

from .helpers import SM, init_upload, make_voice, put_upload

pytestmark = pytest.mark.integration

MACHINES: dict[str, StateMachine] = {"books": BOOK, "chapter_audio": CHAPTER_AUDIO, "jobs": JOB}
# Status a row may be created with. ``uploaded`` books come from tests only, never the API.
INITIAL: dict[str, set[str]] = {
    "books": {BookStatus.UPLOADING.value},
    "chapter_audio": {ChapterAudioStatus.PENDING.value},
    "jobs": {JobStatus.QUEUED.value},
}

_INSTALL = [
    "CREATE TABLE _test_status_edges (id bigserial PRIMARY KEY, tbl text, old text, new text)",
    """
    CREATE FUNCTION _test_record_status_edge() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'INSERT' THEN
        INSERT INTO _test_status_edges (tbl, old, new)
        VALUES (TG_TABLE_NAME, NULL, NEW.status::text);
      ELSIF OLD.status IS DISTINCT FROM NEW.status THEN
        INSERT INTO _test_status_edges (tbl, old, new)
        VALUES (TG_TABLE_NAME, OLD.status::text, NEW.status::text);
      END IF;
      RETURN NULL;
    END $$
    """,
    *(
        f"CREATE TRIGGER _test_status_edges AFTER INSERT OR UPDATE OF status ON {t} "
        "FOR EACH ROW EXECUTE FUNCTION _test_record_status_edge()"
        for t in MACHINES
    ),
]
_UNINSTALL = [
    *(f"DROP TRIGGER IF EXISTS _test_status_edges ON {t}" for t in MACHINES),
    "DROP FUNCTION IF EXISTS _test_record_status_edge()",
    "DROP TABLE IF EXISTS _test_status_edges",
]


@dataclass(frozen=True)
class Edge:
    table: str
    old: str | None
    new: str


@pytest.fixture
async def edges(db_engine: AsyncEngine, db_sessionmaker: SM) -> AsyncIterator[list[Edge]]:
    """Records committed status edges while the test runs; the list is filled at the end
    of the test by :func:`load_edges`."""
    async with db_engine.begin() as conn:
        for stmt in _UNINSTALL + _INSTALL:
            await conn.execute(text(stmt))
    try:
        yield []
    finally:
        async with db_engine.begin() as conn:
            for stmt in _UNINSTALL:
                await conn.execute(text(stmt))


async def load_edges(sm: SM) -> list[Edge]:
    async with sm() as s:
        rows = await s.execute(text("SELECT tbl, old, new FROM _test_status_edges ORDER BY id"))
        return [Edge(*r) for r in rows.all()]


def illegal(recorded: list[Edge]) -> list[Edge]:
    bad: list[Edge] = []
    for e in recorded:
        machine = MACHINES[e.table]
        if e.old is None:
            if e.new not in INITIAL[e.table]:
                bad.append(e)
        elif not machine.can_transition(machine.states(e.old), machine.states(e.new)):
            bad.append(e)
    return bad


def test_illegal_edge_detection() -> None:
    """The checker itself: flags non-edges and bad initial states, accepts real edges."""
    ok = [Edge("books", None, "uploading"), Edge("jobs", "queued", "running")]
    bad = [Edge("books", "ready", "review"), Edge("chapter_audio", None, "done")]
    assert illegal(ok + bad) == bad


@contextlib.asynccontextmanager
async def running_system(sm: SM, storage: Storage) -> AsyncIterator[None]:
    settings = fast_settings(tts_batch_size=4)
    handlers = load_handlers()
    workers = [
        Worker(
            kinds=ROLE_KINDS[role],
            sessionmaker=sm,
            storage=storage,
            settings=settings,
            handlers=handlers,
            on_final_failure=FINAL_FAILURE_HOOKS,
            name=f"edges-{role}",
        )
        for role in (Role.WORKER, Role.DISPATCHER)
    ]
    with override_endpoint_client(InProcessClient(SynthHandler(FakeEngine()))):
        tasks = [asyncio.create_task(w.run()) for w in workers]
        try:
            yield
        finally:
            for w in workers:
                w.stop()
            await asyncio.wait_for(asyncio.gather(*tasks), 10)


async def book_status(sm: SM, book_id: str) -> BookStatus | None:
    async with sm() as s:
        book = await s.get(Book, uuid.UUID(book_id))
        return None if book is None else book.status


async def render_settled(sm: SM, render_id: str) -> bool:
    """No chapter in flight and no queued or running job for the render."""
    rid = uuid.UUID(render_id)
    async with sm() as s:
        statuses = set(
            await s.scalars(select(ChapterAudio.status).where(ChapterAudio.render_id == rid))
        )
        active = await s.scalar(
            select(Job.id)
            .where(Job.render_id == rid, Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]))
            .limit(1)
        )
    in_flight = {ChapterAudioStatus.SYNTHESIZING, ChapterAudioStatus.ASSEMBLING}
    return active is None and not statuses & in_flight


async def upload(client: httpx.AsyncClient, data: bytes) -> str:
    resp = await init_upload(client, data)
    assert resp.status_code == 201, resp.text
    book_id = resp.json()["book"]["id"]
    assert (await put_upload(resp.json()["upload"], data)).status_code == 200
    resp = await client.post(f"/books/{book_id}/uploaded")
    assert resp.status_code == 200, resp.text
    return book_id


async def test_lifecycle_only_uses_allowed_edges(
    client: httpx.AsyncClient,
    db_sessionmaker: SM,
    minio_storage: Storage,
    edges: list[Edge],
) -> None:
    sm = db_sessionmaker
    async with running_system(sm, minio_storage):
        # Upload → parse → review; edit the metadata while in review.
        book_id = await upload(client, epub2_ncx())

        async def in_review() -> bool:
            return await book_status(sm, book_id) == BookStatus.REVIEW

        await wait_until(in_review, within_s=20)
        resp = await client.patch(f"/books/{book_id}", json={"title": "Tên mới"})
        assert resp.status_code == 200, resp.text

        # Confirm, pause and resume straight away, then let it render.
        voice_id = await make_voice(sm)
        resp = await client.post(f"/books/{book_id}/confirm", json={"voice_id": str(voice_id)})
        assert resp.status_code == 200, resp.text
        render_id = resp.json()["render_id"]
        for action in ("pause", "resume", "prioritize"):
            resp = await client.post(f"/processing/{book_id}/{action}")
            assert resp.status_code == 200, (action, resp.text)
        await wait_until(lambda: render_settled(sm, render_id), within_s=60, every_s=0.05)

        # A book lexicon entry changes spoken text: done → stale → re-rendered.
        resp = await client.put(
            "/lexicon",
            json={"book_id": book_id, "entries": [{"term": "làng", "spoken": "thôn"}]},
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["books_queued"] == 1

        async def resegmented() -> bool:
            async with sm() as s:
                statuses = set(
                    await s.scalars(select(Job.status).where(Job.kind == JobKind.RESEGMENT_BOOK))
                )
            return statuses == {JobStatus.DONE}

        await wait_until(resegmented, within_s=30, every_s=0.05)
        await wait_until(lambda: render_settled(sm, render_id), within_s=60, every_s=0.05)

        # A second voice whose engine fails on one sentence; cancel it mid-way, resume it
        # (creating the same render again), then retry what failed.
        bad_voice = await make_voice(sm, name="Giọng hỏng")
        async with sm() as s, s.begin():
            await s.execute(
                text("UPDATE voices SET params = :p WHERE id = :id"),
                {"p": '{"seed": 3, "fail_if_contains": "đò"}', "id": bad_voice},
            )
        resp = await client.post(f"/books/{book_id}/renders", json={"voice_id": str(bad_voice)})
        assert resp.status_code in (200, 201), resp.text
        second = resp.json()["render_id"]
        resp = await client.post(f"/processing/{book_id}/cancel")
        assert resp.status_code == 200, resp.text
        await wait_until(lambda: render_settled(sm, second), within_s=30, every_s=0.05)
        resp = await client.post(f"/books/{book_id}/renders", json={"voice_id": str(bad_voice)})
        assert resp.status_code == 201, resp.text
        assert resp.json()["render_id"] == second
        await wait_until(lambda: render_settled(sm, second), within_s=60, every_s=0.05)
        resp = await client.post(f"/processing/{book_id}/retry")
        assert resp.status_code == 200, resp.text
        await wait_until(lambda: render_settled(sm, second), within_s=60, every_s=0.05)

        # A source that is not a valid book: parse fails for good; retry re-parses it.
        broken = await upload(client, b"PK\x03\x04" + b"not really a zip" * 64)

        async def failed() -> bool:
            return await book_status(sm, broken) == BookStatus.FAILED

        await wait_until(failed, within_s=20)
        resp = await client.post(f"/processing/{broken}/retry")
        assert resp.status_code in (200, 409), resp.text
        await wait_until(failed, within_s=20)

        resp = await client.delete(f"/books/{book_id}")
        assert resp.status_code == 204, resp.text

    recorded = await load_edges(sm)
    seen = {(e.table, e.old, e.new) for e in recorded}
    # The scenario really exercised the interesting edges (else the check is vacuous).
    for expected in [
        ("books", "uploading", "uploaded"),
        ("books", "uploaded", "review"),
        ("books", "review", "ready"),
        ("books", "uploaded", "failed"),
        ("books", "failed", "uploaded"),
        ("chapter_audio", "pending", "synthesizing"),
        ("chapter_audio", "synthesizing", "assembling"),
        ("chapter_audio", "assembling", "done"),
        ("chapter_audio", "done", "stale"),
        ("jobs", "queued", "running"),
        ("jobs", "running", "done"),
        ("jobs", "running", "failed"),
        ("jobs", "queued", "cancelled"),
    ]:
        assert expected in seen, (expected, sorted(seen, key=str))
    assert illegal(recorded) == [], sorted({(e.table, e.old, e.new) for e in illegal(recorded)})
