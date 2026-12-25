"""The request's transaction commits before the response leaves (read-your-writes).

Regression (system tests): with FastAPI's default dependency scope the commit of
``get_db_session`` ran after the response was sent, so ``POST /processing/{id}/pause``
followed at once by ``GET /processing/{id}`` could still show ``paused: false``.
"""

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.main import API_PREFIX

pytestmark = pytest.mark.integration


async def test_commit_happens_before_the_response_is_sent(
    app: FastAPI, client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    order: list[str] = []

    class RecordingSession(AsyncSession):
        async def commit(self) -> None:
            await super().commit()
            order.append("commit")

    factory = async_sessionmaker(
        db_sessionmaker.kw["bind"], class_=RecordingSession, expire_on_commit=False
    )
    app.dependency_overrides[get_session_factory] = lambda: factory

    async def spy(scope: Any, receive: Any, send: Any) -> None:
        async def record(message: Any) -> None:
            if message["type"] == "http.response.start":
                order.append("response")
            await send(message)

        await app(scope, receive, record)

    transport = httpx.ASGITransport(app=spy, client=("203.0.113.10", 50000))
    async with httpx.AsyncClient(
        transport=transport, base_url=f"http://test{API_PREFIX}", headers=client.headers
    ) as c:
        resp = await c.put("/settings/notifications", json={"mode": "off", "hide_titles": True})
    assert resp.status_code == 200, resp.text
    assert order == ["commit", "response"]
