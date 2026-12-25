"""``GET /processing`` and ``GET /processing/{book_id}`` against Postgres (Part I §9.1)."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from app.core.config import Settings
from app.core.db import session_scope
from app.dispatch.dispatcher import STATUS_KEY
from app.jobs import queue
from app.models import (
    BookStatus,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
    Render,
    SegmentFailure,
    Setting,
)
from tests.factories import BookRefs, make_book
from tests.integration.processing.helpers import (
    SM,
    add_synth_job,
    auth_headers,
    make_app,
    make_settings,
    set_chapter,
)

pytestmark = pytest.mark.integration

_CA = ChapterAudioStatus
THREE = (("Một", "a"), ("Hai", "b"), ("Ba", "c"))


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
async def client(db_sessionmaker: SM, settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = make_app(db_sessionmaker, settings)
    headers = await auth_headers(db_sessionmaker)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test/api/v1", headers=headers
    ) as c:
        yield c


async def _list(client: httpx.AsyncClient) -> dict[str, Any]:
    resp = await client.get("/processing")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _by_id(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {b["book_id"]: b for b in body["books"]}


async def _rendering_book(sm: SM, *, priority: int = 100, chars: int = 1000) -> BookRefs:
    """Three chapters of ``chars`` each: ch0 done, ch1 half synthesized (running), ch2 queued."""
    refs = await make_book(sm, chapters=THREE)
    assert refs.render_id is not None
    r, (c0, c1, c2) = refs.render_id, refs.chapter_ids
    await set_chapter(
        sm, r, c0, status=_CA.DONE, total_chars=chars, done_chars=chars, duration_ms=5000
    )
    await set_chapter(sm, r, c1, status=_CA.SYNTHESIZING, total_chars=chars, done_chars=chars // 2)
    await set_chapter(sm, r, c2, total_chars=chars)
    await add_synth_job(sm, r, c1, priority=priority, running=True)
    await add_synth_job(sm, r, c2, priority=priority + 1)
    return refs


async def test_requires_auth(db_sessionmaker: SM, settings: Settings) -> None:
    transport = httpx.ASGITransport(app=make_app(db_sessionmaker, settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as c:
        assert (await c.get("/processing")).status_code == 401
        assert (await c.get(f"/processing/{uuid.uuid4()}")).status_code == 401


async def test_empty(client: httpx.AsyncClient) -> None:
    body = await _list(client)
    assert body["books"] == [] and body["waiting_for_gpu"] is False
    datetime.fromisoformat(body["generated_at"])


async def test_early_stages_have_no_eta(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    uploading = await make_book(sm, status=BookStatus.UPLOADING, with_render=False)
    uploaded = await make_book(sm, status=BookStatus.UPLOADED, with_render=False)
    review = await make_book(sm, status=BookStatus.REVIEW, with_render=False)
    books = _by_id(await _list(client))
    expected = {uploading.book_id: 1, uploaded.book_id: 2, review.book_id: 3}
    for book_id, stage in expected.items():
        card = books[str(book_id)]
        assert card["stage"] == stage
        assert card["progress"] == 0
        assert card["eta_done"] is None and card["eta_first_listen"] is None
        assert card["queue_position"] is None and card["render_id"] is None


async def test_failed_book_reason(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    bad = await make_book(sm, status=BookStatus.FAILED, with_render=False)
    transient = await make_book(sm, status=BookStatus.FAILED, with_render=False)
    upload = await make_book(sm, status=BookStatus.FAILED, with_render=False)
    for refs, error in (
        (bad, "PermanentJobError: unsupported format"),
        (transient, "TimeoutError: s3"),
    ):
        async with session_scope(sm) as s:
            job = await queue.enqueue(
                s, JobKind.PARSE_BOOK, {"book_id": str(refs.book_id)}, priority=1
            )
            await s.execute(
                update(Job)
                .where(Job.id == job.id)
                .values(status=JobStatus.FAILED, last_error=error)
            )
    books = _by_id(await _list(client))
    assert books[str(bad.book_id)]["failed_reason"] == "unsupported format"
    assert books[str(bad.book_id)]["stage"] == 2
    assert books[str(transient.book_id)]["failed_reason"].startswith("The book could not")
    assert books[str(upload.book_id)]["stage"] == 1  # failed before parsing (checksum)
    assert books[str(upload.book_id)]["failed_reason"]


async def test_rendering_book(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    refs = await _rendering_book(db_sessionmaker)
    body = await _list(client)
    card = _by_id(body)[str(refs.book_id)]
    assert card["stage"] == 5
    assert card["progress"] == pytest.approx(1500 / 3000)
    assert card["chapters_ready"] == 1 and card["chapters_total"] == 3
    assert card["can_listen_now"] is True
    assert card["eta_first_listen"] is None  # chapter 1 is already playable
    assert card["queue_position"] == 1
    assert card["paused"] is False and card["cancelled"] is False
    generated = datetime.fromisoformat(body["generated_at"])
    eta_done = datetime.fromisoformat(card["eta_done"])
    # 500 + 1000 chars at 100 chars/s, plus a few seconds of assembly.
    assert 15 <= (eta_done - generated).total_seconds() <= 25
    assert card["eta_remaining_s"] == 300
    assert card["eta_rough"] is True
    rng = card["eta_range"]
    assert datetime.fromisoformat(rng["low"]) < eta_done < datetime.fromisoformat(rng["high"])


async def test_stage_4_and_first_listen(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    refs = await make_book(db_sessionmaker, chapters=THREE)
    assert refs.render_id is not None
    for i, chapter_id in enumerate(refs.chapter_ids):
        await set_chapter(db_sessionmaker, refs.render_id, chapter_id, total_chars=1000)
        await add_synth_job(db_sessionmaker, refs.render_id, chapter_id, priority=10 + 90 * i)
    card = _by_id(await _list(client))[str(refs.book_id)]
    assert card["stage"] == 4  # confirmed, nothing rendered yet
    first = datetime.fromisoformat(card["eta_first_listen"])
    assert first < datetime.fromisoformat(card["eta_done"])
    assert card["can_listen_now"] is False


async def test_assembling_and_done(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    assembling = await make_book(sm, chapters=THREE, chapter_status=_CA.DONE)
    done = await make_book(sm, chapters=THREE, chapter_status=_CA.DONE)
    assert assembling.render_id is not None
    await set_chapter(sm, assembling.render_id, assembling.chapter_ids[2], status=_CA.ASSEMBLING)
    books = _by_id(await _list(client))
    assert books[str(assembling.book_id)]["stage"] == 6
    assert books[str(assembling.book_id)]["eta_done"] is not None
    assert str(done.book_id) not in books  # finished books leave the list

    resp = await client.get(f"/processing/{done.book_id}")
    assert resp.status_code == 200
    detail = resp.json()
    assert detail["stage"] == 7 and detail["progress"] == 1.0
    assert [c["status"] for c in detail["chapters"]] == ["done"] * 3


async def test_queue_order(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    background = await _rendering_book(sm, priority=100)
    urgent = await make_book(sm, chapters=THREE)
    review = await make_book(sm, status=BookStatus.REVIEW, with_render=False)
    assert urgent.render_id is not None
    await add_synth_job(sm, urgent.render_id, urgent.chapter_ids[0], priority=2)
    body = await _list(client)
    order = [b["book_id"] for b in body["books"]]
    # The running job comes first, then the urgent one, then books not in the queue.
    assert order == [str(background.book_id), str(urgent.book_id), str(review.book_id)]
    assert [b["queue_position"] for b in body["books"]] == [1, 2, None]


async def test_paused_cancelled_waiting_and_failed_segments(
    client: httpx.AsyncClient, db_sessionmaker: SM, settings: Settings
) -> None:
    sm = db_sessionmaker
    paused = await _rendering_book(sm)
    active = await _rendering_book(sm, priority=50)
    async with session_scope(sm) as s:
        await s.execute(update(Render).where(Render.id == paused.render_id).values(paused=True))
        s.add(
            Setting(
                key=STATUS_KEY,
                value={"state": "waiting_for_gpu", "since": "2026-12-25T10:00:00+00:00"},
            )
        )
        assert active.render_id is not None
        s.add(
            SegmentFailure(
                render_id=active.render_id,
                segment_key="k" * 64,
                chapter_id=active.chapter_ids[1],
                attempts=settings.tts_segment_max_attempts,
            )
        )
    body = await _list(client)
    assert body["waiting_for_gpu"] is True and body["waiting_since"]
    books = _by_id(body)
    p, a = books[str(paused.book_id)], books[str(active.book_id)]
    assert p["paused"] is True and p["queue_position"] is None and p["eta_done"] is None
    assert p["waiting_for_gpu"] is False  # paused: not waiting for the GPU
    assert a["waiting_for_gpu"] is True and a["has_failed_segments"] is True
    assert p["has_failed_segments"] is False

    async with session_scope(sm) as s:
        await queue.cancel_render(s, active.render_id)
    a = _by_id(await _list(client))[str(active.book_id)]
    assert a["cancelled"] is True and a["eta_done"] is None and a["queue_position"] is None


async def test_failed_chapter_has_no_eta_done(
    client: httpx.AsyncClient, db_sessionmaker: SM
) -> None:
    refs = await _rendering_book(db_sessionmaker)
    assert refs.render_id is not None
    await set_chapter(db_sessionmaker, refs.render_id, refs.chapter_ids[2], status=_CA.FAILED)
    async with session_scope(db_sessionmaker) as s:
        await s.execute(
            update(Job).where(Job.chapter_id == refs.chapter_ids[2]).values(status=JobStatus.FAILED)
        )
    card = _by_id(await _list(client))[str(refs.book_id)]
    assert card["failed_chapters"] == 1 and card["eta_done"] is None and card["stage"] == 5


async def test_detail(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    refs = await _rendering_book(db_sessionmaker)
    resp = await client.get(f"/processing/{refs.book_id}")
    assert resp.status_code == 200, resp.text
    detail = resp.json()
    assert detail["stage"] == 5 and detail["book_id"] == str(refs.book_id)
    chapters = detail["chapters"]
    assert [c["idx"] for c in chapters] == [0, 1, 2]
    assert [c["status"] for c in chapters] == ["done", "synthesizing", "pending"]
    assert [c["done_chars"] for c in chapters] == [1000, 500, 0]
    assert chapters[0]["duration_ms"] == 5000 and chapters[0]["eta"] is None
    eta1, eta2 = (datetime.fromisoformat(c["eta"]) for c in chapters[1:])
    assert eta1 < eta2

    missing = await client.get(f"/processing/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


async def test_detail_before_render(client: httpx.AsyncClient, db_sessionmaker: SM) -> None:
    refs = await make_book(db_sessionmaker, status=BookStatus.REVIEW, with_render=False)
    detail = (await client.get(f"/processing/{refs.book_id}")).json()
    assert detail["stage"] == 3
    assert [c["status"] for c in detail["chapters"]] == [None]
