from __future__ import annotations

import numpy as np
import pytest

from app.audio.concat import FADE_MS, assemble_pcm, ms_to_samples, resample, samples_to_ms
from tests.unit.audio.helpers import SR, item, tone, wav_bytes


def _check_contiguous(sample_rate: int, tolerance_ms: int) -> None:
    items = [
        item(0, para=-1, kind="intro", seconds=0.8, pause_ms=1000),
        item(1, para=0, kind="heading", seconds=1.13, pause_ms=800),
        item(2, para=1, seconds=2.071, pause_ms=250),
        item(3, para=1, seconds=0.5, pause_ms=600),
        item(4, para=3, seconds=1.4, pause_ms=600),
    ]
    out = assemble_pcm(items, sample_rate=sample_rate)
    t = out.timings
    assert t[0].start_ms == 0
    for prev, cur, it in zip(t, t[1:], items, strict=False):
        assert prev.start_ms < prev.end_ms <= cur.start_ms
        assert abs(cur.start_ms - prev.end_ms - it.pause_after_ms) <= tolerance_ms
    assert abs(t[-1].end_ms + items[-1].pause_after_ms - out.duration_ms) <= tolerance_ms
    assert out.pcm.dtype == np.float32 and out.pcm.ndim == 1


def test_timings_contiguous_exact_at_24k() -> None:
    _check_contiguous(SR, tolerance_ms=0)


def test_timings_contiguous_at_44k1() -> None:
    _check_contiguous(44_100, tolerance_ms=1)


def test_timings_follow_sample_counts() -> None:
    out = assemble_pcm([item(0, seconds=1.0, pause_ms=500)], sample_rate=SR)
    assert len(out.pcm) == SR + SR // 2
    assert (out.timings[0].start_ms, out.timings[0].end_ms) == (0, 1000)
    assert out.duration_ms == 1500


def test_failed_segment_becomes_silence_of_fallback_length() -> None:
    items = [
        item(0, seconds=1.0, pause_ms=250),
        item(1, wav=None, fallback_ms=1700, pause_ms=250),
        item(2, seconds=1.0, pause_ms=0),
    ]
    out = assemble_pcm(items, sample_rate=SR)
    failed = out.timings[1]
    assert failed.failed and out.failed_idx == [1]
    assert failed.end_ms - failed.start_ms == 1700
    assert failed.text == "Câu số 1."
    gap = out.pcm[
        ms_to_samples(out.timings[0].end_ms, SR) : ms_to_samples(out.timings[2].start_ms, SR)
    ]
    assert len(gap) == ms_to_samples(250 + 1700 + 250, SR)
    assert not gap.any()
    assert out.duration_ms == 1000 + 250 + 1700 + 250 + 1000


def test_fades_keep_length_and_silence_edges() -> None:
    x = np.full(SR, 0.5, dtype=np.float32)
    out = assemble_pcm([item(0, wav=wav_bytes(x, subtype="FLOAT"), pause_ms=0)], sample_rate=SR)
    fade = ms_to_samples(FADE_MS, SR)
    assert len(out.pcm) == SR
    assert out.pcm[0] == 0.0 and abs(out.pcm[-1]) < 0.5 / fade * 1.01
    assert np.all(np.diff(out.pcm[:fade]) > 0)
    np.testing.assert_allclose(out.pcm[fade:-fade], 0.5)


def test_resampled_segment_keeps_duration_and_pitch() -> None:
    src_rate = 16_000
    wav = wav_bytes(np.sin(2 * np.pi * 1000 * np.arange(src_rate) / src_rate), src_rate, "FLOAT")
    out = assemble_pcm([item(0, wav=wav, pause_ms=0)], sample_rate=SR)
    assert len(out.pcm) == SR
    peak_hz = np.argmax(np.abs(np.fft.rfft(out.pcm))) * SR / len(out.pcm)
    assert peak_hz == pytest.approx(1000, abs=2)


def test_resample_identity_and_ratio() -> None:
    x = tone(0.5)
    assert resample(x, SR, SR) is x
    assert len(resample(x, SR, 44_100)) == round(len(x) * 44_100 / SR)


def test_stereo_is_downmixed() -> None:
    left = tone(1.0)
    stereo = np.stack([left, np.zeros_like(left)], axis=1)
    out = assemble_pcm(
        [item(0, wav=wav_bytes(stereo, subtype="FLOAT"), pause_ms=0)], sample_rate=SR
    )
    fade = ms_to_samples(FADE_MS, SR)
    np.testing.assert_allclose(out.pcm[fade:-fade], left[fade:-fade] / 2, atol=1e-6)


def test_ms_sample_round_trip() -> None:
    assert samples_to_ms(ms_to_samples(1234, 44_100), 44_100) == 1234
    assert ms_to_samples(250, SR) == 6000


def test_empty_chapter_rejected() -> None:
    with pytest.raises(ValueError):
        assemble_pcm([], sample_rate=SR)
