"""``/bookmarks``: idempotent create by client id, list by book in reading order, delete."""

import uuid

import httpx
import pytest
from sqlalchemy import func, select

from app.models import Bookmark
from tests.factories import make_book

from .conftest import SM, assert_error

pytestmark = pytest.mark.integration


async def test_bookmarks(client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM):
    book = await make_book(db_sessionmaker, chapters=[("a",), ("b",), ("c",)])
    other = await make_book(db_sessionmaker)
    c0, c1, c2 = book.chapter_ids

    async def create(chapter_id: uuid.UUID, position_ms: int, **extra: object) -> dict:
        body = {"chapter_id": str(chapter_id), "position_ms": position_ms, **extra}
        resp = await client.post("/bookmarks", json=body, headers=auth)
        assert resp.status_code == 201, resp.text
        return resp.json()

    client_id = uuid.uuid4()
    first = await create(c2, 500, id=str(client_id), note="hay")
    assert first["id"] == str(client_id)
    assert first["book_id"] == str(book.book_id)
    assert first["note"] == "hay"
    # Re-sent (e.g. offline retry): same bookmark, no duplicate, stored values kept.
    again = await create(c2, 999, id=str(client_id), note="khác")
    assert again == first

    b = await create(c0, 9000)
    a = await create(c0, 100)
    d = await create(c1, 0)
    foreign = await create(other.chapter_ids[0], 1)

    resp = await client.get("/bookmarks", params={"book_id": str(book.book_id)}, headers=auth)
    assert resp.status_code == 200
    assert [x["id"] for x in resp.json()] == [a["id"], b["id"], d["id"], first["id"]]
    resp = await client.get("/bookmarks", headers=auth)
    assert {x["id"] for x in resp.json()} == {a["id"], b["id"], d["id"], first["id"], foreign["id"]}

    resp = await client.delete(f"/bookmarks/{b['id']}", headers=auth)
    assert resp.status_code == 204
    assert_error(await client.delete(f"/bookmarks/{b['id']}", headers=auth), 404, "not_found")
    assert_error(await client.delete(f"/bookmarks/{uuid.uuid4()}", headers=auth), 404, "not_found")
    resp = await client.get("/bookmarks", params={"book_id": str(book.book_id)}, headers=auth)
    assert [x["id"] for x in resp.json()] == [a["id"], d["id"], first["id"]]

    async with db_sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(Bookmark)) == 4


async def test_create_validation(client: httpx.AsyncClient, auth: dict, db_sessionmaker: SM):
    book = await make_book(db_sessionmaker)
    resp = await client.post(
        "/bookmarks", json={"chapter_id": str(uuid.uuid4()), "position_ms": 0}, headers=auth
    )
    assert_error(resp, 422, "invalid_reference")
    resp = await client.post(
        "/bookmarks", json={"chapter_id": str(book.chapter_ids[0]), "position_ms": -5}, headers=auth
    )
    assert_error(resp, 422, "validation_error")
