"""``EventHub`` without a database: construction guard, overflow → resync, and the ``eta``
recomputation loop (coalescing, error containment, forgetting finished books)."""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.core.events import Event, EventType
from app.models import BookStatus
from app.processing import hub as hub_mod
from app.processing.hub import RESYNC, EventHub
from app.processing.schemas import ProcessingBook, ProcessingList

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


class FakeSessionmaker:
    kw = {"bind": "postgresql://unused"}

    @contextlib.asynccontextmanager
    async def __call__(self) -> AsyncIterator[None]:
        yield None


def book(book_id: uuid.UUID, *, eta_min: float, position: int | None = 1) -> ProcessingBook:
    return ProcessingBook(
        book_id=book_id,
        title="t",
        authors=[],
        status=BookStatus.READY,
        render_id=None,
        stage=5,
        progress=0.1,
        chapters_ready=0,
        chapters_total=3,
        can_listen_now=False,
        queue_position=position,
        eta_first_listen=None,
        eta_done=NOW + timedelta(minutes=eta_min),
        eta_remaining_s=int(eta_min * 60),
        eta_range=None,
        eta_rough=True,
        paused=False,
        cancelled=False,
        waiting_for_gpu=False,
        failed_reason=None,
        failed_chapters=0,
        has_failed_segments=False,
        created_at=NOW,
    )


@pytest.fixture
def views(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Queue of ``processing_list`` results (an Exception is raised instead)."""
    queue: list[Any] = []

    async def fake_list(session: Any, settings: Settings) -> ProcessingList:
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return ProcessingList(
            books=item, waiting_for_gpu=False, waiting_since=None, generated_at=NOW
        )

    monkeypatch.setattr(hub_mod, "processing_list", fake_list)
    return queue


def make_hub(**settings: Any) -> EventHub:
    return EventHub(
        Settings(eta_event_min_interval_s=0.0, **settings),
        FakeSessionmaker(),  # type: ignore[arg-type]
    )


def test_needs_something_to_listen_on() -> None:
    with pytest.raises(ValueError, match="LISTEN"):
        EventHub(Settings(), async_sessionmaker())


def test_overflowing_client_gets_a_resync() -> None:
    hub = make_hub(sse_client_queue_size=2)
    sub = hub.subscribe()
    for _ in range(3):  # must-deliver events: nothing can be dropped to make room
        hub.publish(EventType.CHAPTER_READY.value, {})
    assert len(sub) == 1
    msg = sub._items[0]  # pyright: ignore[reportPrivateUsage]
    assert msg.event == RESYNC and msg.data == {"reason": "overflow"}


def test_no_eta_work_without_subscribers() -> None:
    hub = make_hub()
    hub.dispatch(Event(EventType.PROGRESS, {"book_id": "b"}))
    hub.request_eta()
    assert hub._eta_task is None  # pyright: ignore[reportPrivateUsage]


async def test_eta_events_anti_jitter_and_forgetting(views: list[Any]) -> None:
    hub = make_hub()
    sub = hub.subscribe()
    a, b = uuid.uuid4(), uuid.uuid4()

    views.append([book(a, eta_min=60), book(b, eta_min=90, position=2)])
    sent = await hub.recompute_eta()
    assert [m.data["book_id"] for m in sent] == [str(a), str(b)]

    views.append([book(a, eta_min=61), book(b, eta_min=90, position=2)])  # jitter: nothing
    assert await hub.recompute_eta() == []

    views.append([book(b, eta_min=90, position=1)])  # a finished; b moved up in the queue
    sent = await hub.recompute_eta()
    assert [m.data["book_id"] for m in sent] == [str(b)]
    assert a not in hub._shown and a not in hub._positions  # pyright: ignore[reportPrivateUsage]
    assert len(sub) == 3

    hub.unsubscribe(sub)  # nobody watching: shown state is forgotten
    assert hub._shown == {}  # pyright: ignore[reportPrivateUsage]


async def test_eta_worker_survives_errors(views: list[Any]) -> None:
    hub = make_hub()
    sub = hub.subscribe()
    views.extend([RuntimeError("db down"), [book(uuid.uuid4(), eta_min=10)]])
    hub.request_eta()
    await asyncio.wait_for(hub._eta_task, 2)  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    assert len(sub) == 0
    hub.request_eta()  # the next request works again
    await asyncio.wait_for(hub._eta_task, 2)  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    assert len(sub) == 1


async def test_tick_loop_polls_for_queue_changes(views: list[Any]) -> None:
    hub = make_hub(eta_poll_interval_s=0.0)  # clamped to 0.1 s
    hub.subscribe()
    views.extend([[book(uuid.uuid4(), eta_min=10)]] * 20)
    task = asyncio.create_task(hub._tick_loop())  # pyright: ignore[reportPrivateUsage]
    await asyncio.sleep(0.35)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert 20 - len(views) >= 2
    await hub.stop()
