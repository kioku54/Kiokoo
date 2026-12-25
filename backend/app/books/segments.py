"""Segment building for a whole book, shared by ``parse_book`` and ``resegment_book``.

Both must produce exactly the same segments for the same source, lexicon, metadata and
settings, otherwise a resegment would mark unchanged chapters stale.
"""

from collections.abc import Sequence
from typing import Any

from app.core.config import Settings
from app.ingest import ParsedChapter
from app.models import SegmentKind
from app.textnorm import Lexicon, PauseConfig, SegmentDraft, build_segments

DEFAULT_LANGUAGE = "vi"


def pause_config(settings: Settings) -> PauseConfig:
    return PauseConfig(
        heading_ms=settings.pause_heading_ms,
        paragraph_end_ms=settings.pause_paragraph_end_ms,
        sentence_ms=settings.pause_sentence_ms,
        intro_ms=settings.pause_intro_ms,
        scene_break_ms=settings.pause_scene_break_ms,
    )


def intro_text(title: str, spoken_title: str | None, authors: Sequence[str]) -> str:
    """Spoken intro at the start of the first chapter: "{title}, {author}, {author}"."""
    spoken = spoken_title or title
    return f"{spoken}, {', '.join(authors)}" if authors else spoken


def build_book_segments(
    chapters: Sequence[ParsedChapter],
    *,
    settings: Settings,
    lexicon: Lexicon,
    intro: str,
    language: str,
) -> list[list[SegmentDraft]]:
    """Segments of every chapter, in chapter order; only chapter idx 0 gets the intro."""
    pauses = pause_config(settings)
    return [
        build_segments(
            chapter.blocks,
            max_chars=settings.segment_max_chars,
            lexicon=lexicon,
            intro=intro if chapter.idx == 0 else None,
            pauses=pauses,
            language=language,
        )
        for chapter in chapters
    ]


def segment_rows(chapter_id: Any, drafts: Sequence[SegmentDraft]) -> list[dict[str, Any]]:
    """Parameter dicts for a bulk ``insert(Segment)``."""
    return [
        {
            "chapter_id": chapter_id,
            "idx": d.idx,
            "para_idx": d.para_idx,
            "kind": SegmentKind(d.kind),
            "text_display": d.text_display,
            "text_tts": d.text_tts,
            "text_hash": d.text_hash,
            "pause_after_ms": d.pause_after_ms,
        }
        for d in drafts
    ]
