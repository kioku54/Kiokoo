"""``app.processing.hub``: SSE framing, per-client queue drop policy, stage mapping."""

import asyncio
import json

from app.core.events import EventType
from app.models import BookStatus
from app.processing.hub import RESYNC, SseMessage, Subscriber
from app.processing.status import RenderStats, stage_of


def msg(i: int, event: str) -> SseMessage:
    return SseMessage(i, event, {"n": i})


def test_sse_framing() -> None:
    text = SseMessage(7, "chapter_ready", {"title": "Sách", "n": 1}).encode()
    lines = text.split("\n")
    assert lines[:2] == ["id: 7", "event: chapter_ready"]
    assert lines[2].startswith("data: ") and json.loads(lines[2][6:]) == {"title": "Sách", "n": 1}
    assert text.endswith("\n\n")


def test_full_queue_drops_oldest_progress_then_eta() -> None:
    sub = Subscriber(3)
    assert sub.offer(msg(1, "progress"))
    assert sub.offer(msg(2, "eta"))
    assert sub.offer(msg(3, "progress"))
    assert sub.offer(msg(4, "chapter_ready"))  # drops #1 (oldest progress)
    assert sub.offer(msg(5, "book_done"))  # drops #3
    assert sub.offer(msg(6, "chapter_ready"))  # no progress left: drops the eta #2
    assert sub.dropped == 3
    assert not sub.offer(msg(7, "book_failed"))  # only must-deliver events queued


async def test_get_waits_and_times_out() -> None:
    sub = Subscriber(10)
    assert await sub.get(0.01) is None

    async def later() -> None:
        await asyncio.sleep(0.01)
        sub.offer(msg(1, EventType.PROGRESS.value))

    task = asyncio.create_task(later())
    got = await sub.get(1.0)
    await task
    assert got is not None and got.id == 1


def test_reset_replaces_queue() -> None:
    sub = Subscriber(2)
    sub.offer(msg(1, "chapter_ready"))
    sub.offer(msg(2, "chapter_ready"))
    sub.reset(msg(3, RESYNC))
    assert len(sub) == 1 and sub.dropped == 2


def test_stages() -> None:
    stats = RenderStats
    assert stage_of(BookStatus.UPLOADING, None) == 1
    assert stage_of(BookStatus.UPLOADED, None) == 2
    assert stage_of(BookStatus.REVIEW, None) == 3
    assert stage_of(BookStatus.FAILED, None) == 1
    assert stage_of(BookStatus.FAILED, None, parsed=True) == 2
    assert stage_of(BookStatus.READY, None) == 4
    assert stage_of(BookStatus.READY, stats(chapters=3, rendering=3)) == 4
    assert stage_of(BookStatus.READY, stats(chapters=3, rendering=3, started=1)) == 5
    assert stage_of(BookStatus.READY, stats(chapters=3, done=2, playable=2, rendering=1)) == 5
    assert stage_of(BookStatus.READY, stats(chapters=3, done=2, assembling=1, started=3)) == 6
    assert stage_of(BookStatus.READY, stats(chapters=3, done=3)) == 7
