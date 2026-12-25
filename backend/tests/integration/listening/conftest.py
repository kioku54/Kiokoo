"""Fixtures for the listening / bookmarks / chapter text / lexicon API tests (M1.9c)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.cli import create_user
from app.core.config import Settings, get_settings
from app.core.db import session_scope
from app.core.storage import Storage
from app.main import API_PREFIX, create_app
from app.models import (
    Book,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Render,
    Voice,
    VoiceKind,
)
from app.render.plan import load_chapter_plan
from tests.fixtures.build_epubs import epub2_ncx
from tests.integration.books.helpers import create_uploaded_book, run_parse

SM = async_sessionmaker[AsyncSession]
USERNAME = "me"
PASSWORD = "correct horse battery staple"
TOTP_KEY = "test-totp-key"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        jwt_secret="test-jwt-secret-at-least-32-bytes-long",  # pyright: ignore[reportArgumentType]
        totp_encryption_key=TOTP_KEY,  # pyright: ignore[reportArgumentType]
    )


@pytest.fixture
def app(db_sessionmaker: SM, settings: Settings) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: db_sessionmaker
    app.dependency_overrides[get_settings] = lambda: settings
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}") as c:
        yield c


@pytest.fixture
async def auth(db_sessionmaker: SM, client: httpx.AsyncClient) -> dict[str, str]:
    """Create the user, log in and return the Authorization header."""
    await create_user(
        db_sessionmaker,
        username=USERNAME,
        password=PASSWORD,
        enable_totp=False,
        force_reset_password=False,
        totp_key=TOTP_KEY,
    )
    resp = await client.post("/auth/login", json={"username": USERNAME, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def assert_error(resp: httpx.Response, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code


@dataclass(frozen=True)
class Rendered:
    book_id: uuid.UUID
    render_id: uuid.UUID
    chapter_ids: list[uuid.UUID]  # by idx


async def rendered_book(sm: SM, storage: Storage) -> Rendered:
    """A book parsed from a real EPUB in MinIO (3 chapters), ``ready``, with one render whose
    chapters are all ``done`` with their current ``chapter_key``."""
    book_id = await create_uploaded_book(sm, storage, epub2_ncx())
    await run_parse(sm, storage, book_id)
    async with session_scope(sm) as s:
        await s.execute(update(Book).where(Book.id == book_id).values(status=BookStatus.READY))
        voice = Voice(name="v", kind=VoiceKind.PRESET, engine="fake", params={"seed": 1})
        s.add(voice)
        await s.flush()
        render = Render(book_id=book_id, voice_id=voice.id, engine="fake", engine_version="1")
        s.add(render)
        await s.flush()
        chapter_ids = list(
            (
                await s.scalars(
                    select(Chapter.id).where(Chapter.book_id == book_id).order_by(Chapter.idx)
                )
            ).all()
        )
        for chapter_id in chapter_ids:
            plan = await load_chapter_plan(s, render.id, chapter_id)
            s.add(
                ChapterAudio(
                    render_id=render.id,
                    chapter_id=chapter_id,
                    status=ChapterAudioStatus.DONE,
                    chapter_key=plan.chapter_key,
                    audio_key=plan.audio_key,
                )
            )
        return Rendered(book_id, render.id, chapter_ids)
