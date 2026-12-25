"""Shared fixtures.

Integration fixtures start real containers via testcontainers (session-scoped, one per test
run). Tests that use them must be marked ``@pytest.mark.integration``; they are skipped when
Docker is not reachable.
"""

from collections.abc import Iterator
from functools import cache

import pytest

from app.core.storage import Storage

POSTGRES_IMAGE = "postgres:17"
# Upstream stopped publishing minio/minio images; this mirror also bundles `mc`.
MINIO_IMAGE = "ghcr.io/coollabsio/minio:RELEASE.2025-10-15T17-29-55Z"
TEST_BUCKET = "audiobook"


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
