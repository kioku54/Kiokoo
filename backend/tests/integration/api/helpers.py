"""Helpers for the books / renders / processing / voices API tests."""

import base64
import hashlib
import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.core.storage import Storage
from app.models import Job, JobKind, Voice, VoiceKind
from tests.fixtures.build_epubs import epub2_ncx
from tests.integration.books.helpers import create_uploaded_book, run_parse

SM = async_sessionmaker[AsyncSession]


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


async def init_upload(
    client: httpx.AsyncClient,
    data: bytes,
    *,
    filename: str = "Sách của tôi.epub",
    size_bytes: int | None = None,
) -> httpx.Response:
    return await client.post(
        "/books/init",
        json={
            "sha256": sha256_hex(data),
            "filename": filename,
            "size_bytes": len(data) if size_bytes is None else size_bytes,
        },
    )


async def put_upload(upload: dict[str, Any], body: bytes) -> httpx.Response:
    """PUT ``body`` straight to MinIO, as the app does."""
    assert upload["method"] == "PUT"
    async with httpx.AsyncClient() as http:
        return await http.put(upload["url"], content=body, headers=upload["headers"])


async def jobs(sm: SM, kind: JobKind | None = None) -> list[Job]:
    async with sm() as s:
        stmt = select(Job).order_by(Job.id)
        if kind is not None:
            stmt = stmt.where(Job.kind == kind)
        return list((await s.scalars(stmt)).all())


async def make_voice(sm: SM, *, engine: str = "fake", name: str = "Giọng A") -> uuid.UUID:
    async with session_scope(sm) as s:
        voice = Voice(name=name, kind=VoiceKind.PRESET, engine=engine, params={"seed": 1})
        s.add(voice)
        await s.flush()
        return voice.id


async def parsed_book(sm: SM, storage: Storage, data: bytes | None = None) -> uuid.UUID:
    """A book parsed by the real ``parse_book`` handler (status ``review``, 3 chapters)."""
    book_id = await create_uploaded_book(sm, storage, data or epub2_ncx())
    await run_parse(sm, storage, book_id)
    return book_id
