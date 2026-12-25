"""Cut a chapter's blocks into TTS segments.

Contract (relied upon by ``parse_book``, ``resegment`` and the synth pipeline):

* Optional intro segment first: ``kind="intro"``, ``para_idx=-1``, ``pause_after_ms=intro_ms``.
* ``para_idx`` of every other segment is the index of its block in the ``blocks`` argument
  (headings included), so it maps straight back to the source paragraph; skipped empty blocks
  leave gaps.
* Heading blocks are never sentence-split; they become one ``heading`` segment, or several if
  their TTS text exceeds ``max_chars``. The last piece gets ``heading_ms``, earlier pieces
  ``sentence_ms``. Headings are normalized with ``heading=True`` (Roman numeral at the start).
* Any other block kind is a paragraph: split into sentences; a sentence whose TTS text is longer
  than ``max_chars`` is cut at ``, ; : –`` then at spaces; the resulting pieces are then packed
  greedily, in order, while the TTS text of the packed piece stays ``<= max_chars``. Packing
  never crosses a paragraph boundary. The last segment of a paragraph gets
  ``paragraph_end_ms``, the others ``sentence_ms``.
* ``text_display`` is the display text of the segment (pieces joined by one space) and
  ``text_tts == normalize_for_tts(text_display, ...)``, so ``len(text_tts) <= max_chars``.
  Exception: a single token whose TTS reading alone is longer than ``max_chars`` (e.g. a very
  long URL) has its TTS text cut at spaces, then hard-cut; the first piece carries the token as
  ``text_display`` and the continuation pieces have ``text_display == ""``.
* Segments whose TTS text contains no letter or digit are skipped. A non-heading block that
  yields no segment at all for that reason (a scene break such as ``* * *``, ``***``, ``—``,
  ``~``) raises the previous segment's ``pause_after_ms`` to at least ``scene_break_ms``
  (``max``, not a sum, so consecutive scene breaks do not pile up). A scene break before any
  segment is ignored.
* ``idx`` is 0-based and contiguous; ``text_hash`` is the sha256 hex of ``text_tts``.

The function is pure and deterministic.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from app.textnorm.lexicon import Lexicon
from app.textnorm.pipeline import normalize_display, normalize_for_tts
from app.textnorm.sentences import split_sentences

SegmentKind = Literal["intro", "heading", "body"]

INTRO_PARA_IDX = -1

_CLAUSE_BREAK = re.compile(r"(?<=[,;:–])\s+")


class BlockLike(Protocol):
    """Read-only view of an ingest block (frozen dataclasses satisfy it)."""

    @property
    def kind(self) -> str: ...  # "heading" | "paragraph"

    @property
    def text(self) -> str: ...


@dataclass(frozen=True)
class PauseConfig:
    heading_ms: int = 800
    paragraph_end_ms: int = 600
    sentence_ms: int = 250
    intro_ms: int = 1000
    scene_break_ms: int = 1200


DEFAULT_PAUSES = PauseConfig()


@dataclass(frozen=True)
class SegmentDraft:
    idx: int
    para_idx: int
    kind: SegmentKind
    text_display: str
    text_tts: str
    text_hash: str  # sha256 hex of text_tts
    pause_after_ms: int


def text_hash(text_tts: str) -> str:
    """sha256 hex digest of the UTF-8 encoded TTS text."""
    return hashlib.sha256(text_tts.encode("utf-8")).hexdigest()


def _has_speech(text: str) -> bool:
    return any(char.isalnum() for char in text)


class _Fitter:
    """Cuts display text into pieces whose TTS text fits ``max_chars``."""

    def __init__(self, normalize: Callable[[str], str], max_chars: int) -> None:
        self._normalize = normalize
        self._max = max_chars
        self._cache: dict[str, str] = {}

    def tts(self, display: str) -> str:
        cached = self._cache.get(display)
        if cached is None:
            cached = self._normalize(display)
            self._cache[display] = cached
        return cached

    def fits(self, display: str) -> bool:
        return len(self.tts(display)) <= self._max

    def cut(self, display: str, level: int = 0) -> list[str]:
        """Pieces of ``display`` that fit (a single overlong token is returned as is)."""
        if self.fits(display):
            return [display]
        if level == 0:
            parts = _CLAUSE_BREAK.split(display)
        elif level == 1:
            parts = display.split(" ")
        else:
            return [display]
        parts = [part for part in parts if part]
        if len(parts) <= 1:
            return self.cut(display, level + 1)
        units: list[str] = []
        for part in parts:
            units.extend(self.cut(part, level + 1))
        return self.pack(units)

    def pack(self, units: Sequence[str]) -> list[str]:
        """Greedily join consecutive units with a space while the TTS text fits."""
        chunks: list[str] = []
        current: str | None = None
        for unit in units:
            if current is None:
                current = unit
                continue
            candidate = f"{current} {unit}"
            if self.fits(candidate):
                current = candidate
            else:
                chunks.append(current)
                current = unit
        if current is not None:
            chunks.append(current)
        return chunks

    def finalize(self, chunks: Sequence[str]) -> list[tuple[str, str]]:
        """``(text_display, text_tts)`` pairs; overlong single tokens are hard-split."""
        pairs: list[tuple[str, str]] = []
        for chunk in chunks:
            tts = self.tts(chunk)
            if len(tts) <= self._max:
                pairs.append((chunk, tts))
                continue
            # Speechless pieces are dropped *before* choosing the one that carries the
            # display text, so the token's display text is never lost with them.
            pieces = [piece for piece in _hard_split(tts, self._max) if _has_speech(piece)]
            for i, piece in enumerate(pieces):
                pairs.append((chunk if i == 0 else "", piece))
        return [(display, tts) for display, tts in pairs if _has_speech(tts)]


def _hard_split(text: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for word in text.split(" "):
        while len(word) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(word[:max_chars])
            word = word[max_chars:]
        if not word:
            continue
        if not current:
            current = word
        elif len(current) + 1 + len(word) <= max_chars:
            current = f"{current} {word}"
        else:
            pieces.append(current)
            current = word
    if current:
        pieces.append(current)
    return pieces


def build_segments(
    blocks: Sequence[BlockLike],
    *,
    max_chars: int,
    lexicon: Lexicon,
    intro: str | None = None,
    pauses: PauseConfig = DEFAULT_PAUSES,
    language: str = "vi",
) -> list[SegmentDraft]:
    """Cut ``blocks`` (one chapter) into ordered segments (see module docstring)."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive")

    body = _Fitter(lambda s: normalize_for_tts(s, lexicon=lexicon, language=language), max_chars)
    head = _Fitter(
        lambda s: normalize_for_tts(s, lexicon=lexicon, language=language, heading=True),
        max_chars,
    )
    segments: list[SegmentDraft] = []

    def emit(
        para_idx: int,
        kind: SegmentKind,
        pairs: Sequence[tuple[str, str]],
        last_pause: int,
    ) -> None:
        for i, (display, tts) in enumerate(pairs):
            pause = last_pause if i == len(pairs) - 1 else pauses.sentence_ms
            segments.append(
                SegmentDraft(
                    idx=len(segments),
                    para_idx=para_idx,
                    kind=kind,
                    text_display=display,
                    text_tts=tts,
                    text_hash=text_hash(tts),
                    pause_after_ms=pause,
                )
            )

    if intro is not None:
        display = normalize_display(intro)
        if display:
            emit(INTRO_PARA_IDX, "intro", body.finalize(body.cut(display)), pauses.intro_ms)

    for para_idx, block in enumerate(blocks):
        display = normalize_display(block.text)
        if not display:
            continue
        if block.kind == "heading":
            emit(para_idx, "heading", head.finalize(head.cut(display)), pauses.heading_ms)
            continue
        units: list[str] = []
        for sentence in split_sentences(display):
            units.extend(body.cut(sentence))
        pairs = body.finalize(body.pack(units))
        if pairs:
            emit(para_idx, "body", pairs, pauses.paragraph_end_ms)
        elif segments:
            last = segments[-1]
            pause = max(last.pause_after_ms, pauses.scene_break_ms)
            segments[-1] = replace(last, pause_after_ms=pause)

    return segments
