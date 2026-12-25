"""``resegment_book`` after lexicon and spoken-title edits."""

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import select, update

from app.books.resegment import ResegmentResult, resegment_book
from app.core.db import session_scope
from app.core.storage import Storage
from app.jobs import priority
from app.models import (
    Book,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    Lexicon,
    Render,
    Segment,
    Voice,
    VoiceKind,
)
from app.render.plan import load_chapter_plan
from tests.fixtures.build_epubs import epub2_ncx

from .helpers import SM, create_uploaded_book, fast_settings, run_parse

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class Rendered:
    book_id: uuid.UUID
    render_id: uuid.UUID
    chapter_ids: list[uuid.UUID]  # by idx


async def _rendered_book(sm: SM, storage: Storage) -> Rendered:
    """A parsed 3-chapter book with one render whose chapters are all ``done``."""
    book_id = await create_uploaded_book(sm, storage, epub2_ncx())
    await run_parse(sm, storage, book_id)
    async with session_scope(sm) as s:
        await s.execute(update(Book).where(Book.id == book_id).values(status=BookStatus.READY))
        voice = Voice(name="v", kind=VoiceKind.PRESET, engine="fake", params={"seed": 1})
        s.add(voice)
        await s.flush()
        render = Render(book_id=book_id, voice_id=voice.id, engine="fake", engine_version="1")
        s.add(render)
        await s.flush()
        chapter_ids = list(
            (
                await s.scalars(
                    select(Chapter.id).where(Chapter.book_id == book_id).order_by(Chapter.idx)
                )
            ).all()
        )
        for chapter_id in chapter_ids:
            plan = await load_chapter_plan(s, render.id, chapter_id)
            s.add(
                ChapterAudio(
                    render_id=render.id,
                    chapter_id=chapter_id,
                    status=ChapterAudioStatus.DONE,
                    chapter_key=plan.chapter_key,
                    audio_key=plan.audio_key,
                )
            )
        return Rendered(book_id, render.id, chapter_ids)


async def _segments(sm: SM, chapter_id: uuid.UUID) -> list[tuple[int, str]]:
    async with sm() as s:
        rows = await s.scalars(
            select(Segment).where(Segment.chapter_id == chapter_id).order_by(Segment.idx)
        )
        return [(r.id, r.text_tts) for r in rows]


async def _statuses(sm: SM, render_id: uuid.UUID) -> dict[uuid.UUID, ChapterAudioStatus]:
    async with sm() as s:
        rows = await s.execute(
            select(ChapterAudio.chapter_id, ChapterAudio.status).where(
                ChapterAudio.render_id == render_id
            )
        )
        return {chapter_id: status for chapter_id, status in rows}


async def _synth_jobs(sm: SM) -> list[tuple[uuid.UUID | None, uuid.UUID | None, int, dict]]:
    async with sm() as s:
        jobs = await s.scalars(select(Job).where(Job.kind == JobKind.SYNTH_CHAPTER))
        return [(j.render_id, j.chapter_id, j.priority, j.payload) for j in jobs]


async def _resegment(sm: SM, storage: Storage, book_id: uuid.UUID) -> ResegmentResult:
    async with session_scope(sm) as s:
        return await resegment_book(s, storage, fast_settings(), book_id)


async def test_lexicon_edit_marks_only_the_affected_chapter_stale(
    db_sessionmaker: SM, minio_storage: Storage
) -> None:
    sm = db_sessionmaker
    refs = await _rendered_book(sm, minio_storage)
    before = [await _segments(sm, c) for c in refs.chapter_ids]

    async with session_scope(sm) as s:
        s.add(Lexicon(book_id=refs.book_id, term="đò", spoken="con đò"))
    result = await _resegment(sm, minio_storage, refs.book_id)

    assert result == ResegmentResult(chapters_changed=1, chapters_stale=1)
    c0, c1, c2 = refs.chapter_ids
    assert await _statuses(sm, refs.render_id) == {
        c0: ChapterAudioStatus.DONE,
        c1: ChapterAudioStatus.STALE,
        c2: ChapterAudioStatus.DONE,
    }
    assert await _synth_jobs(sm) == [
        (
            refs.render_id,
            c1,
            priority.stale(1),
            {"render_id": str(refs.render_id), "chapter_id": str(c1)},
        )
    ]
    after = [await _segments(sm, c) for c in refs.chapter_ids]
    assert after[0] == before[0] and after[2] == before[2]  # rows untouched (same ids)
    assert any("con đò" in text for _, text in after[1])

    # Nothing changed since: no-op.
    assert await _resegment(sm, minio_storage, refs.book_id) == ResegmentResult(0, 0)
    assert [await _segments(sm, c) for c in refs.chapter_ids] == after
    assert len(await _synth_jobs(sm)) == 1


async def test_noop_when_nothing_changed(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    refs = await _rendered_book(sm, minio_storage)
    before = [await _segments(sm, c) for c in refs.chapter_ids]
    async with session_scope(sm) as s:  # a lexicon entry that matches nothing
        s.add(Lexicon(book_id=None, term="XYZ", spoken="ích y dét"))

    assert await _resegment(sm, minio_storage, refs.book_id) == ResegmentResult(0, 0)
    assert [await _segments(sm, c) for c in refs.chapter_ids] == before
    assert set((await _statuses(sm, refs.render_id)).values()) == {ChapterAudioStatus.DONE}
    assert await _synth_jobs(sm) == []


async def test_spoken_title_only_changes_the_intro_chapter(
    db_sessionmaker: SM, minio_storage: Storage
) -> None:
    sm = db_sessionmaker
    refs = await _rendered_book(sm, minio_storage)
    c0, c1, c2 = refs.chapter_ids
    async with session_scope(sm) as s:
        await s.execute(
            update(Book).where(Book.id == refs.book_id).values(spoken_title="Sách mẫu đọc")
        )

    result = await _resegment(sm, minio_storage, refs.book_id)

    assert result == ResegmentResult(chapters_changed=1, chapters_stale=1)
    assert (await _segments(sm, c0))[0][1] == "Sách mẫu đọc"
    assert await _statuses(sm, refs.render_id) == {
        c0: ChapterAudioStatus.STALE,
        c1: ChapterAudioStatus.DONE,
        c2: ChapterAudioStatus.DONE,
    }
    jobs = await _synth_jobs(sm)
    assert [(j[1], j[2]) for j in jobs] == [(c0, priority.stale(0))]


async def test_only_done_chapters_become_stale(db_sessionmaker: SM, minio_storage: Storage) -> None:
    sm = db_sessionmaker
    refs = await _rendered_book(sm, minio_storage)
    c0 = refs.chapter_ids[0]
    async with session_scope(sm) as s:
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.render_id == refs.render_id, ChapterAudio.chapter_id == c0)
            .values(status=ChapterAudioStatus.SYNTHESIZING)
        )
        await s.execute(update(Book).where(Book.id == refs.book_id).values(spoken_title="Khác"))

    result = await _resegment(sm, minio_storage, refs.book_id)

    assert result == ResegmentResult(chapters_changed=1, chapters_stale=0)
    assert (await _statuses(sm, refs.render_id))[c0] is ChapterAudioStatus.SYNTHESIZING
    assert await _synth_jobs(sm) == []
