"""Shared fixtures.

Integration fixtures start real containers via testcontainers (session-scoped, one per test
run). Tests that use them must be marked ``@pytest.mark.integration``; they are skipped when
Docker is not reachable.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from functools import cache
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.db import make_engine, make_sessionmaker
from app.core.storage import Storage
from app.models import Base

POSTGRES_IMAGE = "postgres:17"
# Upstream stopped publishing minio/minio images; this mirror also bundles `mc`.
MINIO_IMAGE = "ghcr.io/coollabsio/minio:RELEASE.2025-10-15T17-29-55Z"
TEST_BUCKET = "audiobook"
BACKEND_DIR = Path(__file__).resolve().parents[1]

# Never let a real ElevenLabs key (shell or backend/.env) reach the test run: settings built
# anywhere in the suite see "not configured" (the environment beats .env, and an empty value
# means None). Only the opt-in live test (tests/live, `make test-live`) gets the real key,
# through the `elevenlabs_live_key` fixture.
_LIVE_ELEVENLABS_KEY = (
    os.environ.get("ELEVENLABS_API_KEY")
    or dotenv_values(BACKEND_DIR / ".env").get("ELEVENLABS_API_KEY")
    or ""
).strip()
os.environ["ELEVENLABS_API_KEY"] = ""


@pytest.fixture
def elevenlabs_live_key() -> str:
    if not _LIVE_ELEVENLABS_KEY:
        pytest.skip("ELEVENLABS_API_KEY is not set (environment or backend/.env)")
    return _LIVE_ELEVENLABS_KEY


@cache
def docker_available() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:
        return False
    return True


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if docker_available():
        return
    skip = pytest.mark.skip(reason="Docker is not available")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    """SQLAlchemy async URL (``postgresql+psycopg://``) of a throwaway Postgres 17."""
    if not docker_available():
        pytest.skip("Docker is not available")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(POSTGRES_IMAGE, driver="psycopg") as pg:
        yield pg.get_connection_url()


@pytest.fixture(scope="session")
def minio_storage() -> Iterator[Storage]:
    """A ``Storage`` against a throwaway MinIO with bucket ``audiobook`` created.

    Internal and public endpoints are the same host-mapped address, so presigned URLs
    are directly fetchable from the test process.
    """
    if not docker_available():
        pytest.skip("Docker is not available")
    from testcontainers.community.minio import MinioContainer

    with MinioContainer(MINIO_IMAGE) as minio:
        cfg = minio.get_config()
        endpoint = f"http://{cfg['endpoint']}"
        storage = Storage(
            internal_endpoint=endpoint,
            public_endpoint=endpoint,
            access_key=cfg["access_key"],
            secret_key=cfg["secret_key"],
            bucket=TEST_BUCKET,
        )
        storage.internal.create_bucket(Bucket=TEST_BUCKET)
        yield storage


# ---- Database ---------------------------------------------------------------------------------


def alembic_config(database_url: str) -> Config:
    """Alembic config for ``backend/alembic.ini`` pointed at ``database_url``.

    Alembic commands are synchronous and ``env.py`` calls ``asyncio.run``: from async code
    run them in a thread, e.g. ``await asyncio.to_thread(command.upgrade, cfg, "head")``.
    """
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


async def create_database(server_url: str, name: str) -> str:
    """(Re)create database ``name`` on the server of ``server_url``; return its URL."""
    engine = make_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()
    return make_url(server_url).set(database=name).render_as_string(hide_password=False)


@pytest.fixture
async def empty_db_url(pg_url: str) -> str:
    """URL of a brand-new empty database (one per test), for migration tests."""
    return await create_database(pg_url, f"empty_{uuid.uuid4().hex[:12]}")


@pytest.fixture(scope="session")
async def migrated_db_url(pg_url: str) -> str:
    """URL of a database migrated to ``head`` once per test session."""
    url = await create_database(pg_url, "kioku_test")
    await asyncio.to_thread(command.upgrade, alembic_config(url), "head")
    return url


@pytest.fixture(scope="session")
async def db_engine(migrated_db_url: str) -> AsyncIterator[AsyncEngine]:
    """Session-wide engine on the migrated database. Prefer ``db_sessionmaker`` in tests."""
    engine = make_engine(migrated_db_url)
    yield engine
    await engine.dispose()


_ALL_TABLES = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)


@pytest.fixture
async def db_sessionmaker(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Sessionmaker on the migrated database; every table is truncated before each test."""
    async with db_engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {_ALL_TABLES} RESTART IDENTITY CASCADE"))
    return make_sessionmaker(db_engine)
