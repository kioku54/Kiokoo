"""``/books/{id}/progress``: last-write-wins sync and lookahead scheduling."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update

from app.core.db import session_scope
from app.jobs import priority, queue
from app.models import ChapterAudio, ChapterAudioStatus, Job, JobKind
from tests.factories import BookRefs, make_book

from .conftest import SM, assert_error

pytestmark = pytest.mark.integration


def _body(refs: BookRefs, chapter: int = 0, *, at: datetime, **extra: Any) -> dict[str, Any]:
    return {
        "render_id": str(refs.render_id),
        "chapter_id": str(refs.chapter_ids[chapter]),
        "position_ms": 1000,
        "speed": 1.0,
        "finished": False,
        "updated_at": at.isoformat(),
        **extra,
    }


async def test_get_404_before_put(client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM):
    refs = await make_book(db_sessionmaker)
    assert_error(
        await client.get(f"/books/{refs.book_id}/progress", headers=auth), 404, "not_found"
    )
    assert_error(
        await client.get(f"/books/{uuid.uuid4()}/progress", headers=auth), 404, "not_found"
    )


async def test_last_write_wins(client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM):
    refs = await make_book(db_sessionmaker, chapters=[("a", "b"), ("c", "d")])
    url = f"/books/{refs.book_id}/progress"
    t1 = datetime.now(UTC) - timedelta(minutes=5)

    resp = await client.put(
        url, json=_body(refs, 1, at=t1, position_ms=4200, speed=1.5), headers=auth
    )
    assert resp.status_code == 200, resp.text
    first = resp.json()
    assert first["applied"] is True
    assert first["progress"]["position_ms"] == 4200
    assert first["progress"]["chapter_id"] == str(refs.chapter_ids[1])
    assert datetime.fromisoformat(first["progress"]["updated_at"]) == t1

    got = await client.get(url, headers=auth)
    assert got.status_code == 200
    assert got.json() == first["progress"]

    # An older write (another device that was offline) loses; the server row is returned.
    resp = await client.put(url, json=_body(refs, 0, at=t1 - timedelta(seconds=1)), headers=auth)
    assert resp.status_code == 200
    assert resp.json() == {"applied": False, "progress": first["progress"]}
    # Same timestamp: not newer, ignored too.
    resp = await client.put(url, json=_body(refs, 0, at=t1, position_ms=1), headers=auth)
    assert resp.json()["applied"] is False

    # A newer write wins.
    t2 = t1 + timedelta(seconds=30)
    resp = await client.put(url, json=_body(refs, 0, at=t2, finished=True), headers=auth)
    assert resp.json()["applied"] is True
    assert resp.json()["progress"]["finished"] is True
    assert (await client.get(url, headers=auth)).json()["chapter_id"] == str(refs.chapter_ids[0])


async def test_future_timestamp_is_clamped(
    client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM
):
    refs = await make_book(db_sessionmaker)
    url = f"/books/{refs.book_id}/progress"
    before = datetime.now(UTC)
    resp = await client.put(url, json=_body(refs, at=before + timedelta(days=1)), headers=auth)
    assert resp.json()["applied"] is True
    stored = datetime.fromisoformat(resp.json()["progress"]["updated_at"])
    assert before <= stored <= datetime.now(UTC)

    # A device with a correct clock can still win right after.
    resp = await client.put(
        url, json=_body(refs, at=datetime.now(UTC) + timedelta(milliseconds=5)), headers=auth
    )
    assert resp.json()["applied"] is True


async def test_references_must_belong_to_the_book(
    client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM
):
    refs = await make_book(db_sessionmaker)
    other = await make_book(db_sessionmaker)
    url = f"/books/{refs.book_id}/progress"
    now = datetime.now(UTC)

    body = _body(refs, at=now) | {"render_id": str(other.render_id)}
    assert_error(await client.put(url, json=body, headers=auth), 422, "invalid_reference")
    body = _body(refs, at=now) | {"chapter_id": str(other.chapter_ids[0])}
    assert_error(await client.put(url, json=body, headers=auth), 422, "invalid_reference")
    body = _body(refs, at=now) | {"render_id": str(uuid.uuid4())}
    assert_error(await client.put(url, json=body, headers=auth), 422, "invalid_reference")
    # Schema validation: naive timestamp, speed out of range, negative position.
    body = _body(refs, at=now) | {"updated_at": "2026-01-01T00:00:00"}
    assert_error(await client.put(url, json=body, headers=auth), 422, "validation_error")
    body = _body(refs, at=now, speed=3.5)
    assert_error(await client.put(url, json=body, headers=auth), 422, "validation_error")
    body = _body(refs, at=now, position_ms=-1)
    assert_error(await client.put(url, json=body, headers=auth), 422, "validation_error")

    resp = await client.put(
        f"/books/{uuid.uuid4()}/progress", json=_body(refs, at=now), headers=auth
    )
    assert_error(resp, 404, "not_found")
    assert_error(await client.get(url, headers=auth), 404, "not_found")  # nothing stored


async def _synth_jobs(sm: SM) -> dict[uuid.UUID | None, int]:
    """chapter_id -> priority of every synth job (asserting there is at most one per chapter)."""
    async with sm() as s:
        rows = (
            await s.execute(
                select(Job.chapter_id, Job.priority).where(Job.kind == JobKind.SYNTH_CHAPTER)
            )
        ).all()
    jobs = {chapter_id: prio for chapter_id, prio in rows}
    assert len(jobs) == len(rows)
    return jobs


async def test_lookahead(client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM):
    sm = db_sessionmaker
    refs = await make_book(sm, chapters=[(f"c{i}", "x") for i in range(7)])
    assert refs.render_id is not None
    render_id = refs.render_id
    c = refs.chapter_ids
    S = ChapterAudioStatus
    statuses = [S.DONE, S.FAILED, S.PENDING, S.DONE, S.STALE, S.PENDING, S.PENDING]
    async with session_scope(sm) as s:
        for chapter_id, status in zip(c, statuses, strict=True):
            await s.execute(
                update(ChapterAudio)
                .where(ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id)
                .values(status=status)
            )

        async def synth(i: int, prio: int) -> None:
            await queue.enqueue(
                s,
                JobKind.SYNTH_CHAPTER,
                {"render_id": str(render_id), "chapter_id": str(c[i])},
                priority=prio,
                render_id=render_id,
                chapter_id=c[i],
            )

        await synth(2, priority.background(2))
        await synth(5, priority.background(5))
        await synth(6, priority.background(6))

    resp = await client.put(
        f"/books/{refs.book_id}/progress", json=_body(refs, 0, at=datetime.now(UTC)), headers=auth
    )
    assert resp.status_code == 200, resp.text

    # The next 2 chapters needing audio after c0 are c2 (pending, job promoted) and c4 (stale,
    # job created); c1 failed and c3 done are skipped; c5 and c6 are untouched.
    assert await _synth_jobs(sm) == {
        c[2]: priority.LOOKAHEAD,
        c[4]: priority.LOOKAHEAD,
        c[5]: priority.background(5),
        c[6]: priority.background(6),
    }

    # Moving on to c4: c5 is promoted, c6 (pending, already has a job) too; no duplicates.
    resp = await client.put(
        f"/books/{refs.book_id}/progress",
        json=_body(refs, 4, at=datetime.now(UTC) + timedelta(milliseconds=1)),
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    assert await _synth_jobs(sm) == {c[i]: priority.LOOKAHEAD for i in (2, 4, 5, 6)}


async def test_requires_auth(client: httpx.AsyncClient, db_sessionmaker: SM):
    book = uuid.uuid4()
    calls = [
        client.get(f"/books/{book}/progress"),
        client.put(f"/books/{book}/progress", json={}),
        client.get("/bookmarks"),
        client.post("/bookmarks", json={}),
        client.delete(f"/bookmarks/{uuid.uuid4()}"),
        client.get(f"/chapters/{uuid.uuid4()}/text"),
        client.get("/lexicon"),
        client.put("/lexicon", json={}),
    ]
    for call in calls:
        assert_error(await call, 401, "not_authenticated")


def test_operation_ids_unique(app) -> None:
    ops = [
        op["operationId"]
        for path in app.openapi()["paths"].values()
        for op in path.values()
        if isinstance(op, dict) and "operationId" in op
    ]
    assert len(ops) == len(set(ops))
    assert {
        "progress_get",
        "progress_put",
        "bookmarks_list",
        "bookmarks_create",
        "bookmarks_delete",
        "chapters_text",
        "lexicon_get",
        "lexicon_put",
    } <= set(ops)
