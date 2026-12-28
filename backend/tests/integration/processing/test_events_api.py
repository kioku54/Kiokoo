"""``GET /events`` end to end: a real uvicorn server (lifespan on) and a streaming httpx client.

httpx's ASGITransport buffers whole responses, so an endless SSE stream needs a socket.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from sqlalchemy import text

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.db import session_scope
from app.core.events import EventType, notify
from app.main import create_app
from app.processing.hub import EventHub
from tests.factories import make_book
from tests.integration.processing.helpers import (
    SM,
    add_synth_job,
    auth_headers,
    make_app,
    make_settings,
)

pytestmark = pytest.mark.integration

TIMEOUT = 5.0


@dataclass
class SseClient:
    """Reads an SSE response into messages (dicts) and comment lines."""

    lines: AsyncIterator[str]
    comments: list[str] = field(default_factory=list)

    async def next_message(self, timeout: float = TIMEOUT) -> dict[str, Any]:  # noqa: ASYNC109
        return await asyncio.wait_for(self._read_message(), timeout)

    async def _read_message(self) -> dict[str, Any]:
        msg: dict[str, Any] = {}
        async for line in self.lines:
            if line == "":
                if "event" in msg:
                    return msg
                msg = {}
                continue
            if line.startswith(":"):
                self.comments.append(line)
                continue
            name, _, value = line.partition(": ")
            msg[name] = json.loads(value) if name == "data" else value
        raise EOFError

    async def next_comment(self, timeout: float = TIMEOUT) -> str:  # noqa: ASYNC109
        async def read() -> str:
            async for line in self.lines:
                if line.startswith(":"):
                    return line
            raise EOFError

        return await asyncio.wait_for(read(), timeout)


def _hub(app: FastAPI) -> EventHub:
    hub = getattr(app.state, "event_hub", None)
    assert isinstance(hub, EventHub)
    return hub


@contextlib.asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[str]:
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        lifespan="on",
        log_level="warning",
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(500):
            if server.started:
                break
            await asyncio.sleep(0.01)
        assert server.started
        port = server.servers[0].sockets[0].getsockname()[1]
        await asyncio.wait_for(_hub(app).connected.wait(), TIMEOUT)
        yield f"http://127.0.0.1:{port}/api/v1"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


@contextlib.asynccontextmanager
async def open_stream(base: str, headers: dict[str, str]) -> AsyncIterator[SseClient]:
    async with (
        httpx.AsyncClient(base_url=base, timeout=TIMEOUT) as client,
        client.stream("GET", "/events", headers=headers) as resp,
    ):
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers["cache-control"] == "no-cache"
        assert resp.headers["x-accel-buffering"] == "no"
        yield SseClient(resp.aiter_lines())


async def _wait_subscribers(app: FastAPI, n: int) -> None:
    hub = _hub(app)
    for _ in range(500):
        if hub.subscribers == n:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"expected {n} subscribers, have {hub.subscribers}")


async def test_unauthenticated(db_sessionmaker: SM) -> None:
    app = make_app(db_sessionmaker, make_settings())
    async with serve(app) as base, httpx.AsyncClient(base_url=base) as client:
        resp = await client.get("/events")
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "not_authenticated"
        resp = await client.get("/events", headers={"Authorization": "Bearer nope"})
        assert resp.status_code == 401


async def test_committed_events_arrive_rolled_back_do_not(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    app = make_app(sm, make_settings())
    headers = await auth_headers(sm)
    async with serve(app) as base, open_stream(base, headers) as sse:
        await _wait_subscribers(app, 1)
        with contextlib.suppress(RuntimeError):
            async with session_scope(sm) as s:
                await notify(s, EventType.BOOK_FAILED, {"book_id": "rolled-back"})
                raise RuntimeError("rollback")
        data = {"book_id": "b1", "render_id": "r1", "chapter_id": "c1", "duration_ms": 1234}
        async with session_scope(sm) as s:
            await notify(s, EventType.CHAPTER_READY, data)
        msg = await sse.next_message()
        assert msg["event"] == "chapter_ready" and msg["data"] == data
        first_id = int(msg["id"])

        async with session_scope(sm) as s:
            await notify(s, EventType.BOOK_DONE, {"book_id": "b1", "render_id": "r1"})
        msg = await sse.next_message()
        assert msg["event"] == "book_done" and int(msg["id"]) > first_id


async def test_heartbeat_and_disconnect(db_sessionmaker: SM) -> None:
    app = make_app(db_sessionmaker, make_settings(sse_heartbeat_s=0.1))
    headers = await auth_headers(db_sessionmaker)
    async with serve(app) as base:
        async with open_stream(base, headers) as sse:
            assert await sse.next_comment(timeout=2) == ": ping"
            await _wait_subscribers(app, 1)
        await _wait_subscribers(app, 0)  # the client left: its queue is released


async def test_stream_through_dev_cors(db_sessionmaker: SM) -> None:
    """A browser dev client (Flutter web) gets the SSE stream cross-origin: preflight for the
    Authorization header, then CORS headers on the streaming response itself."""
    origin = "http://localhost:5173"
    settings = make_settings(sse_heartbeat_s=0.1, environment="dev", cors_allow_origins=[origin])
    app = create_app(settings)
    app.dependency_overrides[get_session_factory] = lambda: db_sessionmaker
    app.dependency_overrides[get_settings] = lambda: settings
    headers = await auth_headers(db_sessionmaker)
    async with serve(app) as base, httpx.AsyncClient(base_url=base, timeout=TIMEOUT) as client:
        resp = await client.options(
            "/events",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["access-control-allow-origin"] == origin
        async with client.stream("GET", "/events", headers={**headers, "Origin": origin}) as r:
            assert r.status_code == 200
            assert r.headers["access-control-allow-origin"] == origin
            assert r.headers["content-type"].startswith("text/event-stream")
            sse = SseClient(r.aiter_lines())
            assert await sse.next_comment(timeout=2) == ": ping"


async def test_resync_after_listen_reconnect(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    app = make_app(sm, make_settings())
    headers = await auth_headers(sm)
    async with serve(app) as base, open_stream(base, headers) as sse:
        await _wait_subscribers(app, 1)
        async with session_scope(sm) as s:
            killed = (
                await s.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND query ILIKE 'LISTEN%' "
                        "AND pid <> pg_backend_pid()"
                    )
                )
            ).all()
        assert killed
        msg = await sse.next_message()
        assert msg["event"] == "resync" and msg["data"] == {"reason": "reconnected"}


async def test_eta_event_after_progress(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_book(sm, chapters=(("Một", "a"),))
    assert refs.render_id is not None
    await add_synth_job(sm, refs.render_id, refs.chapter_ids[0], priority=10)
    app = make_app(sm, make_settings())
    headers = await auth_headers(sm)
    async with serve(app) as base, open_stream(base, headers) as sse:
        await _wait_subscribers(app, 1)
        progress = {"book_id": str(refs.book_id), "done_chars": 1, "total_chars": 4}
        async with session_scope(sm) as s:
            await notify(s, EventType.PROGRESS, progress)
        first = await sse.next_message()
        assert first["event"] == "progress" and first["data"] == progress
        eta = await sse.next_message()
        assert eta["event"] == "eta"
        assert eta["data"]["book_id"] == str(refs.book_id)
        assert eta["data"]["eta_done"] is not None
        assert eta["data"]["queue_position"] == 1
        assert int(eta["id"]) > int(first["id"])
