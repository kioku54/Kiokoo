"""``/lexicon``: replace a scope's entries, validation, resegment of the affected books."""

import uuid

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.core.storage import Storage, get_storage
from app.jobs import priority
from app.models import BookStatus, ChapterAudio, ChapterAudioStatus, Job, JobKind
from tests.factories import make_book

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
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "book_id": None,
        "entries": body["entries"],
        "books_resegmented": 0,
        "chapters_stale": 0,
    }

    book_body = {"book_id": str(refs.book_id), "entries": _entries(("Lan", "Lan"))}
    resp = await client.put("/lexicon", json=book_body, headers=auth)
    assert resp.status_code == 200, resp.text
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


async def test_book_edit_marks_affected_chapter_stale(
    client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM, minio_storage: Storage
):
    refs = await rendered_book(db_sessionmaker, minio_storage)
    c0, c1, c2 = refs.chapter_ids

    body = {"book_id": str(refs.book_id), "entries": _entries(("đò", "con đò"))}
    resp = await client.put("/lexicon", json=body, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["books_resegmented"] == 1
    assert resp.json()["chapters_stale"] == 1

    statuses, jobs = await _state(db_sessionmaker, refs.render_id)
    D, S = ChapterAudioStatus.DONE, ChapterAudioStatus.STALE
    assert statuses == {c0: D, c1: S, c2: D}
    assert jobs == [(c1, priority.stale(1))]

    resp = await client.get(f"/chapters/{c1}/text", headers=auth)
    assert any("đò" in seg["text"] for seg in resp.json()["segments"])  # display text unchanged

    # Same lexicon again: nothing changes.
    resp = await client.put("/lexicon", json=body, headers=auth)
    assert resp.json()["chapters_stale"] == 0


async def test_global_edit_resegments_ready_books(
    client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM, minio_storage: Storage
):
    refs = await rendered_book(db_sessionmaker, minio_storage)
    c0, c1, c2 = refs.chapter_ids

    resp = await client.put(
        "/lexicon", json={"entries": _entries(("Bếp", "cái bếp"))}, headers=auth
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["books_resegmented"] == 1
    assert resp.json()["chapters_stale"] == 1
    statuses, jobs = await _state(db_sessionmaker, refs.render_id)
    assert statuses[c2] is ChapterAudioStatus.STALE
    assert {statuses[c0], statuses[c1]} == {ChapterAudioStatus.DONE}
    assert jobs == [(c2, priority.stale(2))]
