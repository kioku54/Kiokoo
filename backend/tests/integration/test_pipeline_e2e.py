"""End to end: EPUB upload → parse_book → render → synth (fake engine) → assemble → m4a.

Runs the real handlers on two embedded workers (worker + dispatcher roles) against Postgres
and MinIO, with the TTS endpoint in-process. It checks that the stages written separately
agree with each other on keys, statuses and object names.
"""

import asyncio
import json

import pytest
from sqlalchemy import func, select

from app.core.db import session_scope
from app.core.storage import Storage
from app.dispatch.client import InProcessClient
from app.dispatch.dispatcher import override_endpoint_client
from app.jobs import priority, queue
from app.jobs.registry import FINAL_FAILURE_HOOKS, load_handlers
from app.jobs.worker import ROLE_KINDS, Role, Worker
from app.models import (
    Book,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    JobKind,
    Render,
    Segment,
    Voice,
    VoiceKind,
)
from app.render.plan import load_chapter_plan
from app.tts.fake import FakeEngine
from app.tts.handler import SynthHandler
from tests.fixtures.build_epubs import epub3_nav
from tests.integration.books.helpers import SM, create_uploaded_book, enqueue_parse, fast_settings
from tests.integration.jobs.helpers import wait_until

pytestmark = pytest.mark.integration


async def _confirm(sm: SM, book_id) -> tuple:  # mirrors POST /books/{id}/confirm
    async with session_scope(sm) as s:
        voice = Voice(name="Giọng thử", kind=VoiceKind.PRESET, engine="fake", params={"seed": 7})
        s.add(voice)
        await s.flush()
        render = Render(
            book_id=book_id, voice_id=voice.id, engine="fake", engine_version="1", is_default=True
        )
        s.add(render)
        book = await s.get(Book, book_id)
        assert book is not None
        book.status = BookStatus.READY
        await s.flush()
        chapters = (
            await s.execute(
                select(Chapter.id, Chapter.idx, func.sum(func.length(Segment.text_tts)))
                .join(Segment, Segment.chapter_id == Chapter.id)
                .where(Chapter.book_id == book_id)
                .group_by(Chapter.id, Chapter.idx)
                .order_by(Chapter.idx)
            )
        ).all()
        for chapter_id, idx, chars in chapters:
            s.add(
                ChapterAudio(
                    render_id=render.id,
                    chapter_id=chapter_id,
                    status=ChapterAudioStatus.PENDING,
                    total_chars=int(chars),
                )
            )
            await queue.enqueue_unique(
                s,
                JobKind.SYNTH_CHAPTER,
                {"render_id": str(render.id), "chapter_id": str(chapter_id)},
                priority=priority.FIRST_CHAPTER if idx == 0 else priority.background(idx),
                render_id=render.id,
                chapter_id=chapter_id,
            )
        return render.id, [c[0] for c in chapters]


async def test_epub_to_playable_chapters(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    settings = fast_settings(tts_batch_size=4)
    handlers = load_handlers()
    workers = [
        Worker(
            kinds=ROLE_KINDS[role],
            sessionmaker=sm,
            storage=minio_storage,
            settings=settings,
            handlers=handlers,
            on_final_failure=FINAL_FAILURE_HOOKS,
            name=f"e2e-{role}",
        )
        for role in (Role.WORKER, Role.DISPATCHER)
    ]
    with override_endpoint_client(InProcessClient(SynthHandler(FakeEngine()))):
        tasks = [asyncio.create_task(w.run()) for w in workers]
        try:
            book_id = await create_uploaded_book(sm, minio_storage, epub3_nav())
            await enqueue_parse(sm, book_id)

            async def in_review() -> bool:
                async with sm() as s:
                    book = await s.get(Book, book_id)
                    return book is not None and book.status == BookStatus.REVIEW

            await wait_until(in_review, within_s=20)
            render_id, chapter_ids = await _confirm(sm, book_id)
            assert chapter_ids

            async def all_done() -> bool:
                async with sm() as s:
                    statuses = (
                        await s.scalars(
                            select(ChapterAudio.status).where(ChapterAudio.render_id == render_id)
                        )
                    ).all()
                    return all(st == ChapterAudioStatus.DONE for st in statuses)

            await wait_until(all_done, within_s=60, every_s=0.1)
        finally:
            for w in workers:
                w.stop()
            await asyncio.wait_for(asyncio.gather(*tasks), 10)

    async with sm() as s:
        rows = (
            await s.scalars(select(ChapterAudio).where(ChapterAudio.render_id == render_id))
        ).all()
        for row in rows:
            plan = await load_chapter_plan(s, render_id, row.chapter_id)
            # The assembler and the plan agree on keys and object names.
            assert row.chapter_key == plan.chapter_key
            assert row.audio_key == plan.audio_key
            assert row.timings_key == plan.timings_key
            assert row.done_chars == row.total_chars == plan.total_chars
            assert row.duration_ms and row.duration_ms > 0

            m4a = await asyncio.to_thread(minio_storage.get_bytes, plan.audio_key)
            assert m4a[4:8] == b"ftyp"
            timings = json.loads(await asyncio.to_thread(minio_storage.get_bytes, plan.timings_key))
            assert timings["chapter_key"] == plan.chapter_key
            assert timings["duration_ms"] == row.duration_ms
            spoken = [p for p in plan.segments if p.text_display]
            assert len(timings["segments"]) == len(spoken)
            starts = [t["start_ms"] for t in timings["segments"]]
            assert starts == sorted(starts) and starts[0] == 0
