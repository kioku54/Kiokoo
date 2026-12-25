from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.audio.concat import AssemblyItem, assemble_pcm, ms_to_samples
from app.audio.encode import AAC_FRAME_SAMPLES, aac_frame_ms
from app.audio.ffmpeg import decode_pcm
from app.audio.pipeline import ChapterAudio, build_chapter_audio
from tests.unit.audio.helpers import SR, item

CHAPTER_ID = "c0ffee00-0000-4000-8000-000000000001"
KEY = "f" * 64
MAX_ALIGNMENT_MS = 20


def chapter_items() -> list[AssemblyItem]:
    return [
        item(0, para=-1, kind="intro", seconds=1.2, pause_ms=1000, freq=180),
        item(1, para=0, kind="heading", seconds=1.6, pause_ms=800, freq=200),
        item(2, para=1, seconds=2.3, pause_ms=250, freq=240),
        item(3, para=1, seconds=1.7, pause_ms=600, freq=210, amp=0.6),
        item(4, para=2, wav=None, fallback_ms=1500, pause_ms=600),
        item(5, para=3, seconds=1.1, pause_ms=250, freq=260),
        item(6, para=3, text="", seconds=0.9, pause_ms=250, freq=260),
        item(7, para=3, seconds=2.0, pause_ms=600, freq=230, amp=0.25),
        item(8, para=4, seconds=1.4, pause_ms=600, freq=190),
    ]


@pytest.fixture(scope="module")
def chapter() -> ChapterAudio:
    return build_chapter_audio(chapter_items(), chapter_id=CHAPTER_ID, chapter_key=KEY)


@pytest.fixture(scope="module")
def decoded(chapter: ChapterAudio, tmp_path_factory: pytest.TempPathFactory) -> np.ndarray:
    path = tmp_path_factory.mktemp("pipeline") / "chapter.m4a"
    path.write_bytes(chapter.m4a)
    return decode_pcm(path, SR)


def onset_ms(audio: np.ndarray, around_ms: int, window_ms: int = 200) -> float:
    """First sample above 20% of the local peak, searched in ``around_ms ± window_ms``."""
    lo = ms_to_samples(max(0, around_ms - window_ms), SR)
    hi = ms_to_samples(around_ms + window_ms, SR)
    env = np.abs(audio[lo:hi])
    return (lo + int(np.argmax(env > 0.2 * env.max()))) * 1000 / SR


def test_duration_matches_decoded_audio(chapter: ChapterAudio, decoded: np.ndarray) -> None:
    pre_encode = assemble_pcm(chapter_items(), sample_rate=SR)
    assert abs(len(decoded) - len(pre_encode.pcm)) < AAC_FRAME_SAMPLES
    assert abs(chapter.duration_ms - len(decoded) * 1000 / SR) <= 1
    assert chapter.timings["duration_ms"] == chapter.duration_ms
    last = chapter.timings["segments"][-1]
    assert abs(last["end_ms"] + 600 - chapter.duration_ms) <= aac_frame_ms(SR)


def test_segments_align_with_audio(chapter: ChapterAudio, decoded: np.ndarray) -> None:
    errors = []
    for seg in chapter.timings["segments"]:
        if seg["idx"] == 4:  # failed segment: silence, nothing to detect
            continue
        errors.append(abs(onset_ms(decoded, seg["start_ms"]) - seg["start_ms"]))
    assert max(errors) < MAX_ALIGNMENT_MS, errors


def test_failed_segment_is_silent_and_listed(chapter: ChapterAudio, decoded: np.ndarray) -> None:
    assert chapter.failed_idx == [4]
    seg = next(s for s in chapter.timings["segments"] if s["idx"] == 4)
    assert seg["end_ms"] - seg["start_ms"] == 1500
    # Margins absorb AAC pre-echo from neighbouring segments.
    inner = decoded[ms_to_samples(seg["start_ms"] + 50, SR) : ms_to_samples(seg["end_ms"] - 50, SR)]
    assert np.abs(inner).max() < 1e-3


def test_timings_shape(chapter: ChapterAudio) -> None:
    segs = chapter.timings["segments"]
    assert [s["idx"] for s in segs] == [0, 1, 2, 3, 4, 5, 7, 8]  # 6 merged into 5
    assert segs[0]["para"] == -1
    starts = [s["start_ms"] for s in segs]
    assert starts == sorted(starts)
    assert all(a["end_ms"] <= b["start_ms"] for a, b in zip(segs, segs[1:], strict=False))
    assert chapter.stats.audio_s == chapter.duration_ms / 1000
    assert chapter.stats.processing_s > 0


def test_rerun_is_deterministic(chapter: ChapterAudio) -> None:
    again = build_chapter_audio(chapter_items(), chapter_id=CHAPTER_ID, chapter_key=KEY)
    assert again.timings == chapter.timings
    assert again.m4a == chapter.m4a


def test_all_silent_chapter_skips_loudnorm(tmp_path: Path) -> None:
    items = [item(0, wav=None, fallback_ms=2000, pause_ms=500)]
    out = build_chapter_audio(items, chapter_id=CHAPTER_ID, chapter_key=KEY)
    assert abs(out.duration_ms - 2500) <= aac_frame_ms(SR)
    assert out.timings["segments"][0]["end_ms"] == 2000
