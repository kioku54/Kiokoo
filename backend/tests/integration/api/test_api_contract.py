"""API-wide contract: authentication on every feature route, stable operation ids."""

import uuid

import httpx
import pytest
from fastapi import FastAPI

from .conftest import assert_error

pytestmark = pytest.mark.integration

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def test_every_route_has_a_unique_operation_id(app: FastAPI) -> None:
    ids = [
        op.get("operationId")
        for path in app.openapi()["paths"].values()
        for method, op in path.items()
        if method in HTTP_METHODS
    ]
    assert all(ids), ids
    assert len(ids) == len(set(ids))
    assert {
        "books_init",
        "books_uploaded",
        "books_list",
        "books_get",
        "books_update",
        "books_set_cover",
        "books_confirm",
        "books_delete",
        "books_preview",
        "books_isbn_suggestions",
        "renders_create",
        "renders_get",
        "renders_update",
        "renders_chapter_audio",
        "renders_prioritize_chapter",
        "processing_action",
        "voices_list",
        "voices_create",
        "voices_preview",
        "voices_get_preview",
    } <= set(ids)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/books/init"),
        ("GET", "/books"),
        ("GET", "/books/{id}"),
        ("DELETE", "/books/{id}"),
        ("POST", "/books/{id}/confirm"),
        ("GET", "/renders/{id}"),
        ("GET", "/renders/{id}/chapters/{id}/audio"),
        ("POST", "/processing/{id}/pause"),
        ("GET", "/voices"),
        ("POST", "/voices/{id}/preview"),
    ],
)
async def test_requires_token(anon: httpx.AsyncClient, method: str, path: str) -> None:
    resp = await anon.request(method, path.replace("{id}", str(uuid.uuid4())), json={})
    assert_error(resp, 401, "not_authenticated")
