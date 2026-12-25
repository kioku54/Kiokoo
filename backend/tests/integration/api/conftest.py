"""Shared fixtures for API tests: the app wired to the test database and MinIO, and clients
(anonymous, and logged in as the single user)."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.cli import create_user
from app.core.config import Settings, get_settings
from app.core.storage import Storage, get_storage
from app.main import API_PREFIX, create_app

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
def app(
    db_sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    minio_storage: Storage,
) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: db_sessionmaker
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage] = lambda: minio_storage
    return app


@pytest.fixture
async def anon(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=("203.0.113.10", 50000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}") as c:
        yield c


@pytest.fixture
async def client(
    anon: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> httpx.AsyncClient:
    """``anon`` with the access token of a freshly logged-in device."""
    await create_user(
        db_sessionmaker,
        username=USERNAME,
        password=PASSWORD,
        enable_totp=False,
        force_reset_password=False,
        totp_key=TOTP_KEY,
    )
    resp = await anon.post("/auth/login", json={"username": USERNAME, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    anon.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
    return anon


def assert_error(resp: httpx.Response, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code, resp.text
