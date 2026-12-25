import uuid

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.models import Segment
from app.render.plan import PlanNotFound, load_chapter_plan, segment_cache_key
from app.tts import keys
from tests.factories import make_book

pytestmark = pytest.mark.integration


async def test_plan_keys_and_object_names(db_sessionmaker: async_sessionmaker[AsyncSession]):
    refs = await make_book(db_sessionmaker)
    assert refs.render_id is not None
    async with db_sessionmaker() as s:
        plan = await load_chapter_plan(s, refs.render_id, refs.chapter_ids[0])

    assert plan.engine == "fake" and plan.engine_version == "1"
    assert plan.voice_key == keys.voice_key(refs.voice_id, "fake", "1", {"seed": 1})
    assert [p.idx for p in plan.segments] == [0, 1, 2]
    first = plan.segments[0]
    assert first.segment_key == keys.segment_key(plan.voice_key, first.text_tts)
    assert first.cache_key == segment_cache_key(first.segment_key)
    assert first.cache_key.startswith("cache/segments/") and first.cache_key.endswith(".wav")
    assert plan.chapter_key == keys.chapter_key([(p.segment_key, 250) for p in plan.segments])
    assert plan.total_chars == sum(len(p.text_tts) for p in plan.segments)
    stem = f"audio/{refs.book_id}/{refs.render_id}/{refs.chapter_ids[0]}-{plan.chapter_key[:8]}"
    assert plan.audio_key == stem + ".m4a"
    assert plan.timings_key == stem + ".timings.json"


async def test_editing_one_segment_changes_only_its_key(
    db_sessionmaker: async_sessionmaker[AsyncSession],
):
    refs = await make_book(db_sessionmaker)
    assert refs.render_id is not None
    async with db_sessionmaker() as s:
        before = await load_chapter_plan(s, refs.render_id, refs.chapter_ids[0])
    async with session_scope(db_sessionmaker) as s:
        seg_id = await s.scalar(
            select(Segment.id).where(Segment.chapter_id == refs.chapter_ids[0], Segment.idx == 1)
        )
        await s.execute(update(Segment).where(Segment.id == seg_id).values(text_tts="Khác."))
    async with db_sessionmaker() as s:
        after = await load_chapter_plan(s, refs.render_id, refs.chapter_ids[0])

    changed = [
        a.idx
        for a, b in zip(before.segments, after.segments, strict=True)
        if a.segment_key != b.segment_key
    ]
    assert changed == [1]
    assert before.chapter_key != after.chapter_key


async def test_chapter_of_another_book_is_not_found(
    db_sessionmaker: async_sessionmaker[AsyncSession],
):
    a = await make_book(db_sessionmaker)
    b = await make_book(db_sessionmaker)
    assert a.render_id is not None
    async with db_sessionmaker() as s:
        with pytest.raises(PlanNotFound):
            await load_chapter_plan(s, a.render_id, b.chapter_ids[0])
        with pytest.raises(PlanNotFound):
            await load_chapter_plan(s, uuid.uuid4(), a.chapter_ids[0])
