"""``write_pcm`` (streamed to disk) produces exactly what ``assemble_pcm`` builds in memory.

The pipeline switched to the streamed form so a chapter is never held in memory whole
(a 2-hour chapter peaked at 1.5 GiB RSS before, docs/perf-report.md).
"""

from __future__ import annotations

import tracemalloc
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.audio.concat import assemble_pcm, write_pcm
from tests.unit.audio.helpers import SR, item, tone, wav_bytes


def _items() -> list:
    return [
        item(0, para=-1, kind="intro", seconds=0.8, pause_ms=1000),
        item(1, para=0, kind="heading", seconds=1.13, pause_ms=800),
        item(2, para=1, seconds=2.071, pause_ms=250, freq=330.0),
        item(3, para=1, wav=None, fallback_ms=700, pause_ms=250),  # failed segment
        item(4, para=2, wav=wav_bytes(tone(0.9, sample_rate=16_000), 16_000), pause_ms=600),
    ]


@pytest.mark.parametrize("sample_rate", [SR, 44_100])
def test_same_samples_and_timings(tmp_path: Path, sample_rate: int) -> None:
    items = _items()
    in_memory = assemble_pcm(items, sample_rate=sample_rate)
    track = write_pcm(items, tmp_path / "c.wav", sample_rate=sample_rate)

    data, rate = sf.read(tmp_path / "c.wav", dtype="float32")
    assert rate == sample_rate
    assert sf.info(str(tmp_path / "c.wav")).subtype == "FLOAT"
    np.testing.assert_array_equal(data, in_memory.pcm)
    assert track.samples == len(in_memory.pcm)
    assert track.timings == in_memory.timings
    assert track.duration_ms == in_memory.duration_ms
    assert track.failed_idx == in_memory.failed_idx == [3]


def test_empty_chapter_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_pcm([], tmp_path / "c.wav", sample_rate=SR)


def test_memory_stays_at_one_segment(tmp_path: Path) -> None:
    """60 segments of 2 s: in memory the chapter is ~11 MiB of float32, twice (parts +
    concatenation); streamed, only about one decoded segment is alive at a time."""
    wav = wav_bytes(tone(2.0))
    items = [item(i, wav=wav, pause_ms=250) for i in range(60)]
    chapter_mib = 60 * 2.25 * SR * 4 / 2**20

    tracemalloc.start()
    try:
        write_pcm(items, tmp_path / "c.wav", sample_rate=SR)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak / 2**20 < chapter_mib / 4
