"""``/settings/notifications`` against a real Postgres."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.cli import create_user
from app.core.config import Settings, get_settings
from app.core.settings_store import NOTIFICATIONS_KEY, get_json, put_json
from app.main import API_PREFIX, create_app

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]
PASSWORD = "correct horse battery staple"
PATH = "/settings/notifications"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        jwt_secret="test-jwt-secret-at-least-32-bytes-long",  # pyright: ignore[reportArgumentType]
        totp_encryption_key="test-totp-key",  # pyright: ignore[reportArgumentType]
    )


@pytest.fixture
def app(db_sessionmaker: SM, settings: Settings) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: db_sessionmaker
    app.dependency_overrides[get_settings] = lambda: settings
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=("203.0.113.10", 50000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}") as c:
        yield c


@pytest.fixture
async def auth(client: httpx.AsyncClient, db_sessionmaker: SM) -> dict[str, str]:
    await create_user(
        db_sessionmaker,
        username="me",
        password=PASSWORD,
        enable_totp=False,
        force_reset_password=False,
        totp_key="test-totp-key",
    )
    resp = await client.post("/auth/login", json={"username": "me", "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_defaults(client: httpx.AsyncClient, auth: dict[str, str]) -> None:
    resp = await client.get(PATH, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"mode": "milestones", "hide_titles": False}


async def test_update_and_read_back(
    client: httpx.AsyncClient, auth: dict[str, str], db_sessionmaker: SM
) -> None:
    body = {"mode": "every_chapter", "hide_titles": True}
    resp = await client.put(PATH, json=body, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json() == body
    assert (await client.get(PATH, headers=auth)).json() == body

    resp = await client.put(PATH, json={"mode": "off"}, headers=auth)  # full replace
    assert resp.json() == {"mode": "off", "hide_titles": False}
    async with db_sessionmaker() as s:
        assert await get_json(s, NOTIFICATIONS_KEY) == {"mode": "off", "hide_titles": False}


@pytest.mark.parametrize(
    "body",
    [{"mode": "sometimes"}, {"hide_titles": "maybe"}, {"mode": "off", "extra": 1}],
)
async def test_validation(
    client: httpx.AsyncClient, auth: dict[str, str], body: dict[str, object]
) -> None:
    resp = await client.put(PATH, json=body, headers=auth)
    assert resp.status_code == 422, resp.text
    assert set(resp.json()["error"]) >= {"code", "message"}


async def test_corrupt_stored_value_falls_back_to_defaults(
    client: httpx.AsyncClient, auth: dict[str, str], db_sessionmaker: SM
) -> None:
    async with db_sessionmaker() as s, s.begin():
        await put_json(s, NOTIFICATIONS_KEY, {"mode": 42})
    resp = await client.get(PATH, headers=auth)
    assert resp.json() == {"mode": "milestones", "hide_titles": False}


async def test_requires_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get(PATH)).status_code == 401
    resp = await client.put(PATH, json={"mode": "off"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "not_authenticated"
