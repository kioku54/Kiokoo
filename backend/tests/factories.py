"""Shared database factories for integration tests (book → chapters → segments → render).

Builds rows directly, without ingest or the API, so pipeline stages can be tested alone.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import session_scope
from app.models import (
    Book,
    BookFormat,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Render,
    Segment,
    SegmentKind,
    Voice,
    VoiceKind,
)
from app.textnorm import text_hash

DEFAULT_TEXTS: tuple[str, ...] = (
    "Chương một",
    "Buổi sáng hôm ấy trời trong và lạnh.",
    "Anh bước ra khỏi nhà, nhìn về phía con đường làng.",
)


@dataclass(frozen=True)
class BookRefs:
    book_id: uuid.UUID
    voice_id: uuid.UUID
    render_id: uuid.UUID | None
    chapter_ids: list[uuid.UUID]


async def make_book(
    sm: async_sessionmaker[AsyncSession],
    *,
    chapters: Sequence[Sequence[str]] = (DEFAULT_TEXTS,),
    status: BookStatus = BookStatus.READY,
    engine: str = "fake",
    engine_version: str = "1",
    voice_params: dict[str, Any] | None = None,
    with_render: bool = True,
    chapter_status: ChapterAudioStatus = ChapterAudioStatus.PENDING,
    pause_ms: int = 250,
) -> BookRefs:
    """Create a book whose chapter ``i`` has one segment per text in ``chapters[i]``.

    The first text of each chapter is a heading, the rest are body sentences of paragraph 1.
    With ``with_render`` a default render and ``chapter_audio`` rows are created too.
    """
    async with session_scope(sm) as s:
        book = Book(
            status=status,
            source_key="books/x/source.epub",
            source_sha=uuid.uuid4().hex,
            format=BookFormat.EPUB,
            title="Sách thử",
        )
        voice = Voice(
            name="Giọng thử",
            kind=VoiceKind.PRESET,
            engine=engine,
            params=voice_params or {"seed": 1},
        )
        s.add_all([book, voice])
        await s.flush()

        chapter_rows: list[Chapter] = []
        for ci, texts in enumerate(chapters):
            chapter = Chapter(
                book_id=book.id,
                idx=ci,
                title=texts[0] if texts else f"c{ci}",
                char_count=sum(len(t) for t in texts),
            )
            s.add(chapter)
            await s.flush()
            chapter_rows.append(chapter)
            for si, text in enumerate(texts):
                s.add(
                    Segment(
                        chapter_id=chapter.id,
                        idx=si,
                        para_idx=0 if si == 0 else 1,
                        kind=SegmentKind.HEADING if si == 0 else SegmentKind.BODY,
                        text_display=text,
                        text_tts=text,
                        text_hash=text_hash(text),
                        pause_after_ms=pause_ms,
                    )
                )

        render_id: uuid.UUID | None = None
        if with_render:
            render = Render(
                book_id=book.id,
                voice_id=voice.id,
                engine=engine,
                engine_version=engine_version,
                is_default=True,
            )
            s.add(render)
            await s.flush()
            render_id = render.id
            s.add_all(
                ChapterAudio(
                    render_id=render.id,
                    chapter_id=c.id,
                    status=chapter_status,
                    total_chars=c.char_count,
                )
                for c in chapter_rows
            )
        return BookRefs(book.id, voice.id, render_id, [c.id for c in chapter_rows])
