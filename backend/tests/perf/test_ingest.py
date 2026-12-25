"""Ingest: parse_epub, build_segments, the parse_book handler and resegment_book (T4 §1).

Books: the Part II §2 baseline (450k chars / 25 chapters, an 80,000-word novel) and a long
one (1.5M chars / 200 chapters).
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.books.resegment import resegment_book
from app.books.segments import build_book_segments, intro_text
from app.core.config import Settings
from app.core.db import session_scope
from app.core.storage import Storage
from app.ingest import parse_epub
from app.models import (
    Book,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Lexicon,
    Render,
    Segment,
    Voice,
    VoiceKind,
)
from app.render.plan import load_chapter_plan
from app.textnorm import Lexicon as TextLexicon
from tests.perf.helpers import parse_now
from tests.perf.stats import timed, traced_peak_mb
from tests.perf.synthetic import synthetic_epub

pytestmark = [pytest.mark.perf, pytest.mark.integration]

SM = async_sessionmaker[AsyncSession]
BOOKS = {
    "novel_450k_25ch": {"chapters": 25, "total_chars": 450_000},
    "long_1500k_200ch": {"chapters": 200, "total_chars": 1_500_000},
}


class LoopLag:
    """Max lateness of a 10 ms ticker: how long the event loop was blocked (GIL-bound work in
    ``to_thread`` also starves the loop)."""

    def __init__(self) -> None:
        self.max_s = 0.0
        self._task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        while True:
            t = time.perf_counter()
            await asyncio.sleep(0.01)
            self.max_s = max(self.max_s, time.perf_counter() - t - 0.01)

    def __enter__(self) -> "LoopLag":
        self._task = asyncio.get_running_loop().create_task(self._run())
        return self

    def __exit__(self, *exc: object) -> None:
        assert self._task is not None
        self._task.cancel()


@pytest.mark.parametrize("name", list(BOOKS))
def test_parse_and_segment_cpu(name: str, record: Callable[[str, dict[str, Any]], None]) -> None:
    spec = BOOKS[name]
    (data, chars), gen_s = timed(synthetic_epub, **spec)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]

    parsed, parse_s = timed(parse_epub, data)
    _, parse_peak = traced_peak_mb(parse_epub, data)
    assert len(parsed.chapters) == spec["chapters"]

    def segment() -> list[Any]:
        return build_book_segments(
            parsed.chapters,
            settings=settings,
            lexicon=TextLexicon(),
            intro=intro_text("Sách", None, ["Tác giả"]),
            language="vi",
        )

    drafts, seg_s = timed(segment)
    _, seg_peak = traced_peak_mb(segment)
    segs = [d for chapter in drafts for d in chapter]
    tts_chars = sum(len(d.text_tts) for d in segs)
    record(
        f"ingest.{name}",
        {
            "epub_kib": round(len(data) / 1024),
            "body_chars": chars,
            "chapters": len(parsed.chapters),
            "segments": len(segs),
            "avg_segment_tts_chars": round(tts_chars / len(segs), 1),
            "parse_epub_s": round(parse_s, 3),
            "parse_epub_peak_mib": round(parse_peak, 1),
            "build_segments_s": round(seg_s, 3),
            "build_segments_peak_mib": round(seg_peak, 1),
            "segment_throughput_kchars_s": round(chars / seg_s / 1000, 1),
            "generate_s": round(gen_s, 3),
        },
    )
    assert parse_s < 10 and seg_s < 120


async def _render_with_done_chapters(sm: SM, book_id: Any) -> int:
    """A default render whose chapters are all ``done`` with their current chapter_key."""
    async with session_scope(sm) as s:
        voice = Voice(name="v", kind=VoiceKind.PRESET, engine="fake", params={"seed": 1})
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
        chapter_ids = (await s.scalars(select(Chapter.id).where(Chapter.book_id == book_id))).all()
        for cid in chapter_ids:
            s.add(ChapterAudio(render_id=render.id, chapter_id=cid, status=ChapterAudioStatus.DONE))
        await s.flush()
        for cid in chapter_ids:
            plan = await load_chapter_plan(s, render.id, cid)
            row = await s.get(ChapterAudio, {"render_id": render.id, "chapter_id": cid})
            assert row is not None
            row.chapter_key = plan.chapter_key
        return len(chapter_ids)


@pytest.mark.parametrize("name", list(BOOKS))
async def test_parse_book_handler_and_resegment(
    name: str,
    perf_sm: SM,
    minio_storage: Storage,
    record: Callable[[str, dict[str, Any]], None],
) -> None:
    sm = perf_sm
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    data, _ = synthetic_epub(**BOOKS[name], seed=7)

    with LoopLag() as lag:
        started = time.perf_counter()
        book_id = await parse_now(sm, minio_storage, settings, data)
        handler_s = time.perf_counter() - started
    async with sm() as s:
        book = await s.get(Book, book_id)
        assert book is not None and book.status is BookStatus.REVIEW
        n_segments = await s.scalar(
            select(func.count())
            .select_from(Segment)
            .join(Chapter, Chapter.id == Segment.chapter_id)
            .where(Chapter.book_id == book_id)
        )
    chapters = await _render_with_done_chapters(sm, book_id)

    # No-op resegment: nothing changed, every chapter compared and kept.
    async with session_scope(sm) as s:
        started = time.perf_counter()
        noop = await resegment_book(s, minio_storage, settings, book_id)
        noop_s = time.perf_counter() - started
    assert noop.chapters_changed == 0

    # Lexicon change touching every chapter: rows replaced, every done chapter -> stale + job.
    async with session_scope(sm) as s:
        s.add(Lexicon(book_id=book_id, term="Minh", spoken="Mính"))
    with LoopLag() as lag2:
        async with session_scope(sm) as s:
            started = time.perf_counter()
            changed = await resegment_book(s, minio_storage, settings, book_id)
            reseg_s = time.perf_counter() - started
    assert changed.chapters_changed == chapters
    assert changed.chapters_stale == chapters

    record(
        f"ingest.{name}",
        {
            "parse_book_handler_s": round(handler_s, 3),
            "parse_book_loop_block_max_ms": round(lag.max_s * 1000, 1),
            "segments_inserted": n_segments,
            "resegment_noop_s": round(noop_s, 3),
            "resegment_lexicon_all_chapters_s": round(reseg_s, 3),
            "resegment_loop_block_max_ms": round(lag2.max_s * 1000, 1),
        },
    )
    assert handler_s < 120 and reseg_s < 180
