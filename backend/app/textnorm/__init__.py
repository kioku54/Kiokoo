"""Vietnamese text normalization and segmentation (pure Python, no I/O)."""

from app.textnorm.lexicon import EMPTY_LEXICON, Lexicon, LexiconEntry
from app.textnorm.numbers import read_integer
from app.textnorm.pipeline import normalize_display, normalize_for_tts
from app.textnorm.segmenter import (
    INTRO_PARA_IDX,
    BlockLike,
    PauseConfig,
    SegmentDraft,
    build_segments,
    text_hash,
)
from app.textnorm.sentences import split_sentences

__all__ = [
    "EMPTY_LEXICON",
    "INTRO_PARA_IDX",
    "BlockLike",
    "Lexicon",
    "LexiconEntry",
    "PauseConfig",
    "SegmentDraft",
    "build_segments",
    "normalize_display",
    "normalize_for_tts",
    "read_integer",
    "split_sentences",
    "text_hash",
]
