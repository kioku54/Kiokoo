"""Render plan of one chapter: the single place that derives content keys and object names.

The dispatcher (synth), the assembler and the resegment service all need the same view of a
chapter for a given render: its ordered segments, each segment's ``segment_key``, the
``chapter_key`` and the MinIO object names. Computing them anywhere else risks two parts of
the system disagreeing on a key (architecture Part II §6, bucket layout in Part I §8).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chapter, Render, Segment, SegmentKind, Voice
from app.tts import keys


class PlanNotFound(LookupError):
    """The render, its voice or the chapter does not exist (or belong together)."""


@dataclass(frozen=True)
class PlannedSegment:
    segment_id: int
    idx: int
    para_idx: int
    kind: SegmentKind
    text_display: str
    text_tts: str
    pause_after_ms: int
    segment_key: str

    @property
    def cache_key(self) -> str:
        return segment_cache_key(self.segment_key)

    @property
    def chars(self) -> int:
        return len(self.text_tts)


@dataclass(frozen=True)
class ChapterPlan:
    render_id: uuid.UUID
    chapter_id: uuid.UUID
    book_id: uuid.UUID
    chapter_idx: int
    voice_id: uuid.UUID
    engine: str
    engine_version: str
    voice_params: dict[str, Any]
    voice_key: str
    segments: tuple[PlannedSegment, ...]
    chapter_key: str

    @property
    def total_chars(self) -> int:
        """Progress unit (architecture §5): characters of ``text_tts``."""
        return sum(s.chars for s in self.segments)

    @property
    def audio_key(self) -> str:
        return audio_object_key(self.book_id, self.render_id, self.chapter_id, self.chapter_key)

    @property
    def timings_key(self) -> str:
        return timings_object_key(self.book_id, self.render_id, self.chapter_id, self.chapter_key)


def render_voice_key(render: Render, voice: Voice) -> str:
    """``voice_key`` of a render: the voice spoken by the render's pinned engine version."""
    return keys.voice_key(voice.id, render.engine, render.engine_version, voice.params)


def segment_cache_key(segment_key: str) -> str:
    return f"cache/segments/{segment_key}.wav"


def _audio_stem(
    book_id: uuid.UUID, render_id: uuid.UUID, chapter_id: uuid.UUID, chapter_key: str
) -> str:
    return f"audio/{book_id}/{render_id}/{chapter_id}-{chapter_key[:8]}"


def audio_object_key(
    book_id: uuid.UUID, render_id: uuid.UUID, chapter_id: uuid.UUID, chapter_key: str
) -> str:
    return _audio_stem(book_id, render_id, chapter_id, chapter_key) + ".m4a"


def timings_object_key(
    book_id: uuid.UUID, render_id: uuid.UUID, chapter_id: uuid.UUID, chapter_key: str
) -> str:
    return _audio_stem(book_id, render_id, chapter_id, chapter_key) + ".timings.json"


def voice_preview_key(voice_id: uuid.UUID, voice_key: str) -> str:
    """Preview WAV of a voice (G10); the ``voice_key`` part changes with engine version/params."""
    return f"voices/{voice_id}/preview-{voice_key[:8]}.wav"


def compute_chapter_key(segments: Sequence[PlannedSegment]) -> str:
    return keys.chapter_key([(s.segment_key, s.pause_after_ms) for s in segments])


def plan_segments(voice_key: str, rows: Sequence[Segment]) -> tuple[PlannedSegment, ...]:
    """Key already-loaded segment rows (sorted by ``idx``) for one voice."""
    ordered = sorted(rows, key=lambda r: r.idx)
    return tuple(
        PlannedSegment(
            segment_id=r.id,
            idx=r.idx,
            para_idx=r.para_idx,
            kind=r.kind,
            text_display=r.text_display,
            text_tts=r.text_tts,
            pause_after_ms=r.pause_after_ms,
            segment_key=keys.segment_key(voice_key, r.text_tts),
        )
        for r in ordered
    )


async def load_chapter_plan(
    session: AsyncSession, render_id: uuid.UUID, chapter_id: uuid.UUID
) -> ChapterPlan:
    """Load and key one chapter of one render. Raises ``PlanNotFound``."""
    row = (
        await session.execute(
            select(Render, Voice, Chapter)
            .join(Voice, Voice.id == Render.voice_id)
            .join(Chapter, Chapter.book_id == Render.book_id)
            .where(Render.id == render_id, Chapter.id == chapter_id)
        )
    ).one_or_none()
    if row is None:
        raise PlanNotFound(f"render {render_id} / chapter {chapter_id}")
    render, voice, chapter = row.tuple()

    seg_rows = (
        await session.scalars(
            select(Segment).where(Segment.chapter_id == chapter_id).order_by(Segment.idx)
        )
    ).all()
    vkey = render_voice_key(render, voice)
    segments = plan_segments(vkey, seg_rows)
    return ChapterPlan(
        render_id=render.id,
        chapter_id=chapter.id,
        book_id=render.book_id,
        chapter_idx=chapter.idx,
        voice_id=voice.id,
        engine=render.engine,
        engine_version=render.engine_version,
        voice_params=dict(voice.params),
        voice_key=vkey,
        segments=segments,
        chapter_key=compute_chapter_key(segments),
    )
