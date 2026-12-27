"""``/lexicon``: replace a scope's entries, validation, background resegment of affected books."""

import uuid

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.core.events import EventType
from app.core.storage import Storage, get_storage
from app.jobs import priority
from app.models import BookStatus, ChapterAudio, ChapterAudioStatus, Job, JobKind, JobStatus
from tests.factories import make_book
from tests.integration.books.helpers import collect_events, run_resegments

from .conftest import SM, assert_error, rendered_book

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _storage(app: FastAPI, minio_storage: Storage) -> None:
    app.dependency_overrides[get_storage] = lambda: minio_storage


def _entries(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"term": t, "spoken": s} for t, s in pairs]


async def test_global_and_book_scopes(client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM):
    # make_book books have no source in MinIO: keep them out of the resegment (status uploaded).
    refs = await make_book(db_sessionmaker, status=BookStatus.UPLOADED, with_render=False)

    resp = await client.get("/lexicon", headers=auth)
    assert resp.json() == {"book_id": None, "entries": []}

    body = {
        "book_id": None,
        "entries": _entries(("TP.HCM", "thành phố Hồ Chí Minh"), ("AI", "ây ai")),
    }
    resp = await client.put("/lexicon", json=body, headers=auth)
    assert resp.status_code == 202, resp.text
    assert resp.json() == {"book_id": None, "entries": body["entries"], "books_queued": 0}

    book_body = {"book_id": str(refs.book_id), "entries": _entries(("Lan", "Lan"))}
    resp = await client.put("/lexicon", json=book_body, headers=auth)
    assert resp.status_code == 202, resp.text
    assert resp.json()["books_queued"] == 0  # the book is not in review/ready
    assert resp.json()["entries"] == book_body["entries"]

    resp = await client.get("/lexicon", headers=auth)
    assert resp.json()["entries"] == body["entries"]  # global scope untouched
    resp = await client.get("/lexicon", params={"book_id": str(refs.book_id)}, headers=auth)
    assert resp.json() == {"book_id": str(refs.book_id), "entries": book_body["entries"]}

    # Replace (not merge), whitespace trimmed; an empty list clears the scope.
    resp = await client.put(
        "/lexicon", json={"entries": _entries(("  v.v. ", " vân vân "))}, headers=auth
    )
    assert resp.json()["entries"] == _entries(("v.v.", "vân vân"))
    resp = await client.put(
        "/lexicon", json={"book_id": str(refs.book_id), "entries": []}, headers=auth
    )
    assert resp.json()["entries"] == []
    resp = await client.get("/lexicon", headers=auth)
    assert resp.json()["entries"] == _entries(("v.v.", "vân vân"))


@pytest.mark.parametrize(
    "entries",
    [
        _entries(("", "x")),
        _entries(("   ", "x")),
        _entries(("x" * 101, "x")),
        _entries(("x", "y" * 301)),
        _entries(("AI", "a"), ("AI", "b")),
        _entries(*[(f"t{i}", "x") for i in range(2001)]),
    ],
)
async def test_validation(client: httpx.AsyncClient, auth: dict, entries: list[dict[str, str]]):
    resp = await client.put("/lexicon", json={"entries": entries}, headers=auth)
    assert_error(resp, 422, "validation_error")


async def test_unknown_book(client: httpx.AsyncClient, auth: dict):
    book_id = str(uuid.uuid4())
    assert_error(
        await client.get("/lexicon", params={"book_id": book_id}, headers=auth), 404, "not_found"
    )
    resp = await client.put("/lexicon", json={"book_id": book_id, "entries": []}, headers=auth)
    assert_error(resp, 404, "not_found")


async def _state(sm: SM, render_id: uuid.UUID) -> tuple[dict, list]:
    async with sm() as s:
        statuses = dict(
            (
                await s.execute(
                    select(ChapterAudio.chapter_id, ChapterAudio.status).where(
                        ChapterAudio.render_id == render_id
                    )
                )
            ).all()
        )
        jobs = (
            await s.execute(
                select(Job.chapter_id, Job.priority).where(Job.kind == JobKind.SYNTH_CHAPTER)
            )
        ).all()
    return statuses, list(jobs)


async def _resegment_jobs(sm: SM) -> list[tuple[str, int, JobStatus]]:
    async with sm() as s:
        rows = await s.execute(
            select(Job.payload["book_id"].astext, Job.priority, Job.status)
            .where(Job.kind == JobKind.RESEGMENT_BOOK)
            .order_by(Job.id)
        )
        return [tuple(r) for r in rows]  # pyright: ignore[reportReturnType]


async def test_book_edit_marks_affected_chapter_stale(
    client: httpx.AsyncClient,
    auth: dict,
    db_sessionmaker: SM,
    minio_storage: Storage,
    migrated_db_url: str,
):
    refs = await rendered_book(db_sessionmaker, minio_storage)
    c0, c1, c2 = refs.chapter_ids
    D, S = ChapterAudioStatus.DONE, ChapterAudioStatus.STALE

    body = {"book_id": str(refs.book_id), "entries": _entries(("đò", "con đò"))}
    resp = await client.put("/lexicon", json=body, headers=auth)
    assert resp.status_code == 202, resp.text
    assert resp.json()["books_queued"] == 1
    # The request only queued the work: nothing is stale yet.
    statuses, jobs = await _state(db_sessionmaker, refs.render_id)
    assert set(statuses.values()) == {D} and jobs == []
    assert await _resegment_jobs(db_sessionmaker) == [
        (str(refs.book_id), priority.RESEGMENT_BOOK, JobStatus.QUEUED)
    ]
    # A second edit before the job ran does not queue a second job.
    resp = await client.put(
        "/lexicon", json=body | {"entries": _entries(("đò", "con đò"), ("x", "y"))}, headers=auth
    )
    assert resp.json()["books_queued"] == 1
    resp = await client.put("/lexicon", json=body, headers=auth)
    assert len(await _resegment_jobs(db_sessionmaker)) == 1

    async with collect_events(migrated_db_url) as received:
        assert await run_resegments(db_sessionmaker, minio_storage) == [JobStatus.DONE]
    done = [e.data for e in received if e.type is EventType.BOOK_RESEGMENTED]
    assert done == [{"book_id": str(refs.book_id), "chapters_changed": 1, "chapters_stale": 1}]

    statuses, jobs = await _state(db_sessionmaker, refs.render_id)
    assert statuses == {c0: D, c1: S, c2: D}
    assert jobs == [(c1, priority.stale(1))]

    resp = await client.get(f"/chapters/{c1}/text", headers=auth)
    assert any("đò" in seg["text"] for seg in resp.json()["segments"])  # display text unchanged

    # Same lexicon again: no term changed, nothing is queued.
    resp = await client.put("/lexicon", json=body, headers=auth)
    assert resp.status_code == 202
    assert resp.json()["books_queued"] == 0
    assert len(await _resegment_jobs(db_sessionmaker)) == 1


async def test_global_edit_resegments_ready_books(
    client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM, minio_storage: Storage
):
    refs = await rendered_book(db_sessionmaker, minio_storage)
    c0, c1, c2 = refs.chapter_ids

    resp = await client.put(
        "/lexicon", json={"entries": _entries(("Bếp", "cái bếp"))}, headers=auth
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["books_queued"] == 1
    assert await run_resegments(db_sessionmaker, minio_storage) == [JobStatus.DONE]
    statuses, jobs = await _state(db_sessionmaker, refs.render_id)
    assert statuses[c2] is ChapterAudioStatus.STALE
    assert {statuses[c0], statuses[c1]} == {ChapterAudioStatus.DONE}
    assert jobs == [(c2, priority.stale(2))]


async def test_global_edit_skips_books_that_do_not_mention_a_changed_term(
    client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM, minio_storage: Storage
):
    await rendered_book(db_sessionmaker, minio_storage)
    resp = await client.put(
        "/lexicon", json={"entries": _entries(("Zyxwvut", "không có"))}, headers=auth
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["books_queued"] == 0
    # Removing that term again changes nothing either.
    resp = await client.put("/lexicon", json={"entries": []}, headers=auth)
    assert resp.json()["books_queued"] == 0
    # Matching is a superset of the lexicon's: case-insensitive, and any word of the term.
    resp = await client.put("/lexicon", json={"entries": _entries(("bếp zz", "x"))}, headers=auth)
    assert resp.json()["books_queued"] == 1


async def test_resegment_job_skips_a_book_no_longer_in_review_or_ready(
    client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM, minio_storage: Storage
):
    refs = await rendered_book(db_sessionmaker, minio_storage)
    body = {"book_id": str(refs.book_id), "entries": _entries(("đò", "con đò"))}
    assert (await client.put("/lexicon", json=body, headers=auth)).json()["books_queued"] == 1
    resp = await client.delete(f"/books/{refs.book_id}", headers=auth)
    assert resp.status_code == 204, resp.text
    # Deleting the book cancelled its queued resegment.
    assert await _resegment_jobs(db_sessionmaker) == [
        (str(refs.book_id), priority.RESEGMENT_BOOK, JobStatus.CANCELLED)
    ]
