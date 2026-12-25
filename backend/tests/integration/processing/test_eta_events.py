"""Server-side ``eta`` events (anti-jitter, queue order, throttling) and ETA accuracy samples."""

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.core.db import session_scope
from app.core.events import Event, EventType
from app.eta.accuracy import (
    MAX_SAMPLES,
    eta_range,
    mark_synth_started,
    record_chapter_finished,
    record_eta_sample,
)
from app.models import ChapterAudio, EtaSample
from app.processing.hub import EventHub, SseMessage
from app.render.plan import load_chapter_plan
from tests.factories import BookRefs, make_book
from tests.integration.processing.helpers import SM, add_synth_job, make_settings, set_chapter

pytestmark = pytest.mark.integration


async def _queued_book(sm: SM, *, priority: int, chars: int = 1000) -> BookRefs:
    refs = await make_book(sm, chapters=(("Một", "a"),))
    assert refs.render_id is not None
    await set_chapter(sm, refs.render_id, refs.chapter_ids[0], total_chars=chars)
    await add_synth_job(sm, refs.render_id, refs.chapter_ids[0], priority=priority)
    return refs


def _events(sent: list[SseMessage]) -> dict[str, dict[str, Any]]:
    return {m.data["book_id"]: m.data for m in sent}


async def test_eta_events_anti_jitter_and_queue_order(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    hub = EventHub(make_settings(), sm)
    hub.subscribe()
    a = await _queued_book(sm, priority=100, chars=100_000)  # ~17 min alone
    assert a.render_id is not None
    render_id, chapter_id = a.render_id, a.chapter_ids[0]
    first = _events(await hub.recompute_eta())
    assert set(first) == {str(a.book_id)} and first[str(a.book_id)]["queue_position"] == 1

    assert await hub.recompute_eta() == []  # nothing changed

    # +3000 chars = +30 s: under 10 % and under 5 min -> not shown.
    await set_chapter(sm, render_id, chapter_id, total_chars=103_000)
    assert await hub.recompute_eta() == []
    # +60000 chars = +10 min -> shown.
    await set_chapter(sm, render_id, chapter_id, total_chars=160_000)
    assert set(_events(await hub.recompute_eta())) == {str(a.book_id)}

    # A more urgent book jumps ahead: both positions change -> both get an event.
    b = await _queued_book(sm, priority=2, chars=100)
    sent = _events(await hub.recompute_eta())
    assert sent[str(b.book_id)]["queue_position"] == 1
    assert sent[str(a.book_id)]["queue_position"] == 2


async def test_dispatch_forwards_events_and_throttles_recompute(db_sessionmaker: SM) -> None:
    hub = EventHub(make_settings(eta_event_min_interval_s=0.3), db_sessionmaker)
    sub = hub.subscribe()
    calls = 0

    async def fake_recompute() -> list[SseMessage]:
        nonlocal calls
        calls += 1
        return []

    hub.recompute_eta = fake_recompute  # pyright: ignore[reportAttributeAccessIssue]
    hub.dispatch(Event(EventType.CHAPTER_READY, {"book_id": "b"}))
    hub.dispatch(Event(EventType.ETA, {"book_id": "b"}))  # trigger only: not forwarded
    await asyncio.sleep(0.05)
    assert calls == 1  # the first request runs at once
    for _ in range(5):
        hub.dispatch(Event(EventType.PROGRESS, {"book_id": "b"}))
    await asyncio.sleep(0.05)
    assert calls == 1  # within the minimum interval: wait
    await asyncio.sleep(0.4)
    assert calls == 2  # the burst is coalesced into one trailing run
    events = []
    while (msg := await sub.get(0)) is not None:
        events.append(msg.event)
    assert events == ["chapter_ready"] + ["progress"] * 5
    await hub.stop()


async def test_accuracy_samples(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_book(sm)
    assert refs.render_id is not None
    render_id, chapter_id = refs.render_id, refs.chapter_ids[0]
    settings = make_settings()
    async with session_scope(sm) as s:
        plan = await load_chapter_plan(s, render_id, chapter_id)
        await mark_synth_started(s, settings, plan)
    async with sm() as s:
        row = await s.get_one(ChapterAudio, {"render_id": render_id, "chapter_id": chapter_id})
        started, predicted = row.synth_started_at, row.eta_predicted_at
    assert started is not None and predicted is not None and predicted > started

    async with session_scope(sm) as s:  # a second claim keeps the first stamps
        await mark_synth_started(s, settings, plan)
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.chapter_id == chapter_id)
            .values(synth_started_at=started - timedelta(seconds=10))
        )
    async with session_scope(sm) as s:
        sample = await record_chapter_finished(s, render_id, chapter_id)
    assert sample is not None and sample.actual_s >= 10
    async with sm() as s:
        row = await s.get_one(ChapterAudio, {"render_id": render_id, "chapter_id": chapter_id})
        assert row.synth_started_at is None and row.eta_predicted_at is None
    async with session_scope(sm) as s:  # no stamps -> no sample
        assert await record_chapter_finished(s, render_id, chapter_id) is None

    async with session_scope(sm) as s:
        for i in range(MAX_SAMPLES + 5):
            await record_eta_sample(s, render_id, chapter_id, 100.0, 50.0 + i)
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(EtaSample)) == MAX_SAMPLES
        rng = await eta_range(s)
    assert not rng.rough and rng.samples == MAX_SAMPLES
    assert 0.5 < rng.p10 < rng.p90 < 1.1


async def test_rollback_after_claim_keeps_nothing(db_sessionmaker: SM) -> None:
    """The stamps commit with the dispatcher's claim transaction, never alone."""
    sm = db_sessionmaker
    refs = await make_book(sm)
    assert refs.render_id is not None
    with pytest.raises(RuntimeError):
        async with session_scope(sm) as s:
            plan = await load_chapter_plan(s, refs.render_id, refs.chapter_ids[0])
            await mark_synth_started(s, make_settings(), plan)
            raise RuntimeError
    async with sm() as s:
        started = await s.scalar(select(ChapterAudio.synth_started_at))
    assert started is None
