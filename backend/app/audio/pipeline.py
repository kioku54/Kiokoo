"""Stage 6 without I/O to storage or the DB: segments in, ``.m4a`` bytes and timings out.

Synchronous and CPU/subprocess bound; the ``assemble_chapter`` job handler runs it in a thread.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from app.audio.concat import AssemblyItem, samples_to_ms, write_pcm
from app.audio.encode import DEFAULT_SAMPLE_RATE, ENCODER_OFFSET_MS, encode_m4a
from app.audio.ffmpeg import decoded_samples
from app.audio.loudnorm import DEFAULT_TARGET, LoudnessTarget, loudnorm_filter, measure_loudness
from app.audio.timings import build_timings


@dataclass(frozen=True)
class AssemblyStats:
    processing_s: float
    audio_s: float


@dataclass(frozen=True)
class ChapterAudio:
    m4a: bytes
    timings: dict[str, Any]
    duration_ms: int  # decoded duration of ``m4a``
    stats: AssemblyStats
    failed_idx: list[int]  # segments rendered as silence


def build_chapter_audio(
    items: Sequence[AssemblyItem],
    *,
    chapter_id: UUID | str,
    chapter_key: str,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    target: LoudnessTarget = DEFAULT_TARGET,
) -> ChapterAudio:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="kioku-assemble-") as tmp:
        src, dst = Path(tmp, "chapter.wav"), Path(tmp, "chapter.m4a")
        # Streamed: never holds the whole chapter in memory (a 2-hour chapter is 660 MiB).
        assembled = write_pcm(items, src, sample_rate=sample_rate)
        measured = measure_loudness(src, target)
        audio_filter = loudnorm_filter(target, measured, sample_rate) if measured else None
        encode_m4a(src, dst, sample_rate=sample_rate, audio_filter=audio_filter)
        m4a = dst.read_bytes()
        duration_ms = samples_to_ms(decoded_samples(dst, sample_rate), sample_rate)
    timings = build_timings(
        assembled.timings,
        chapter_id=chapter_id,
        chapter_key=chapter_key,
        duration_ms=duration_ms,
        offset_ms=ENCODER_OFFSET_MS,
    )
    return ChapterAudio(
        m4a=m4a,
        timings=timings,
        duration_ms=duration_ms,
        stats=AssemblyStats(processing_s=time.perf_counter() - started, audio_s=duration_ms / 1000),
        failed_idx=assembled.failed_idx,
    )
