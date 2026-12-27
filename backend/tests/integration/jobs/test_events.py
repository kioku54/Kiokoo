"""``app.core.events``: payload contract and limits, reconnecting listener."""

import asyncio
import contextlib

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.core.events import (
    MAX_PAYLOAD_BYTES,
    Event,
    EventTooLarge,
    EventType,
    listen,
    notify,
    to_conninfo,
)

pytestmark = pytest.mark.integration


def test_event_types_contract() -> None:
    assert {t.value for t in EventType} == {
        "book_ready_for_review",
        "progress",
        "chapter_ready",
        "eta",
        "book_done",
        "book_failed",
        "render_failed",
        "book_resegmented",
    }


def test_encode_is_compact_and_round_trips() -> None:
    event = Event(EventType.PROGRESS, {"book_id": "b", "done_chars": 10, "title": "Sách"})
    text = event.encode()
    assert " " not in text and "Sách" in text
    assert Event.decode(text) == event


def test_conninfo_drops_the_sqlalchemy_driver() -> None:
    conninfo = to_conninfo("postgresql+psycopg://u:p%40ss@h:5432/db")
    assert conninfo == "postgresql://u:p%40ss@h:5432/db"


async def test_notify_rejects_large_and_unknown_events(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_scope(db_sessionmaker) as s:
        with pytest.raises(EventTooLarge):
            await notify(s, EventType.ETA, {"blob": "x" * MAX_PAYLOAD_BYTES})
        with pytest.raises(ValueError):
            await notify(s, "nope", {})
        await notify(s, "eta", {"blob": "x" * (MAX_PAYLOAD_BYTES - 100)})  # just fits


async def test_listen_reconnects_after_connection_loss(
    db_sessionmaker: async_sessionmaker[AsyncSession], migrated_db_url: str
) -> None:
    app_name = "kioku-listen-test"
    url = f"{migrated_db_url}?application_name={app_name}"
    connects = 0
    connected = asyncio.Event()
    received: asyncio.Queue[Event] = asyncio.Queue()

    def on_connect() -> None:
        nonlocal connects
        connects += 1
        connected.set()

    async def run() -> None:
        async for event in listen(url, on_connect=on_connect, health_check_s=0.2):
            received.put_nowait(event)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(connected.wait(), 5)
        connected.clear()
        async with session_scope(db_sessionmaker) as s:  # kill the listener's backend
            await s.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE application_name = :name"
                ),
                {"name": app_name},
            )
        await asyncio.wait_for(connected.wait(), 10)
        assert connects == 2
        async with session_scope(db_sessionmaker) as s:
            await notify(s, EventType.BOOK_DONE, {"book_id": "b"})
        got = await asyncio.wait_for(received.get(), 5)
        assert got == Event(EventType.BOOK_DONE, {"book_id": "b"})
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
