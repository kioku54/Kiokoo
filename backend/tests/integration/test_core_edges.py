"""Edge paths of ``app.core``: state-machine guards, storage errors that must not be mistaken
for "object missing", and the event listener's resilience to bad payloads and idle links."""

import asyncio
import contextlib
import copy
import uuid
from enum import StrEnum

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.core.events import RENDER_EVENTS, Event, EventType, listen
from app.core.states import _machine, transition
from app.core.storage import Storage
from app.models import ChapterAudio, ChapterAudioStatus, Device

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]


# ---- states -----------------------------------------------------------------------------


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class Shape(StrEnum):
    ROUND = "round"


def test_machine_rejects_edges_of_another_enum() -> None:
    with pytest.raises(TypeError, match="not of Color"):
        _machine("colors", Color, [(Color.RED, Shape.ROUND)])  # type: ignore[list-item]
    assert _machine("colors", Color, [(Color.RED, Color.BLUE)]).can_transition(
        Color.RED, Color.BLUE
    )


async def test_transition_guards(db_sessionmaker: SM) -> None:
    async with session_scope(db_sessionmaker) as s:
        with pytest.raises(TypeError, match="no state machine"):
            await transition(s, Device, uuid.uuid4(), ChapterAudioStatus.DONE)
        with pytest.raises(ValueError, match="pk must have keys"):
            await transition(
                s, ChapterAudio, {"render_id": uuid.uuid4()}, ChapterAudioStatus.PENDING
            )


# ---- storage ----------------------------------------------------------------------------


def test_other_storage_errors_are_not_object_missing(minio_storage: Storage) -> None:
    """A missing bucket (misconfiguration) must raise, not look like a missing object —
    otherwise e.g. the dispatcher would re-render a whole book into the void."""
    wrong = copy.copy(minio_storage)
    wrong.bucket = "no-such-bucket"
    with pytest.raises(ClientError):
        wrong.get_bytes_or_none("a/key")
    assert minio_storage.get_bytes_or_none(f"missing/{uuid.uuid4()}") is None
    assert minio_storage.head(f"missing/{uuid.uuid4()}") is None


# ---- events -----------------------------------------------------------------------------


async def test_listen_skips_malformed_payloads_and_survives_idle_probes(
    db_sessionmaker: SM, migrated_db_url: str
) -> None:
    received: list[Event] = []
    connected = asyncio.Event()

    async def on_connect() -> None:  # an async callback is awaited
        connected.set()

    async def run() -> None:
        async for event in listen(migrated_db_url, on_connect=on_connect, health_check_s=0.05):
            received.append(event)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(connected.wait(), 5)
        await asyncio.sleep(0.2)  # several idle health-check probes
        async with db_sessionmaker() as s, s.begin():
            for payload in ("not json", '{"type": "nope"}', '{"data": {}}', "[]"):
                await s.execute(
                    text("SELECT pg_notify(:c, :p)"), {"c": RENDER_EVENTS, "p": payload}
                )
            good = Event(EventType.BOOK_DONE, {"book_id": "b"}).encode()
            await s.execute(text("SELECT pg_notify(:c, :p)"), {"c": RENDER_EVENTS, "p": good})
        for _ in range(100):
            if received:
                break
            await asyncio.sleep(0.02)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert received == [Event(EventType.BOOK_DONE, {"book_id": "b"})]
