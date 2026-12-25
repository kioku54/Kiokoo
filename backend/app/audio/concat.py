"""Join a chapter's segment WAVs into one mono PCM track with per-segment timings.

Timings are derived from sample counts while the track is built, so they match the audio by
construction (architecture Part I §9.3). Each segment is followed by ``pause_after_ms`` of
silence, including the last one.

:func:`write_pcm` streams the track to a float WAV one segment at a time (what the pipeline
uses: memory stays at one decoded segment instead of the whole chapter twice, which for a
2-hour chapter was ~1.1 GiB, docs/perf-report.md); :func:`assemble_pcm` returns it in memory.
Both produce the same samples and timings.
"""

from __future__ import annotations

import io
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from app.textnorm.segmenter import SegmentKind

FADE_MS = 5


@dataclass(frozen=True)
class AssemblyItem:
    idx: int
    para_idx: int
    kind: SegmentKind
    text_display: str
    pause_after_ms: int
    # None: the segment failed to render (gap G7); ``fallback_ms`` of silence stands in for it.
    wav: bytes | None
    fallback_ms: int


@dataclass(frozen=True)
class SegmentTiming:
    idx: int
    para_idx: int
    kind: SegmentKind
    text: str
    start_ms: int
    end_ms: int  # end of the speech; the pause follows
    failed: bool


@dataclass(frozen=True)
class AssembledAudio:
    pcm: np.ndarray  # float32, mono
    sample_rate: int
    timings: list[SegmentTiming]

    @property
    def duration_ms(self) -> int:
        return samples_to_ms(len(self.pcm), self.sample_rate)

    @property
    def failed_idx(self) -> list[int]:
        return [t.idx for t in self.timings if t.failed]


def samples_to_ms(samples: int, sample_rate: int) -> int:
    return (samples * 1000 + sample_rate // 2) // sample_rate


def ms_to_samples(ms: int, sample_rate: int) -> int:
    return (ms * sample_rate + 500) // 1000


def resample(x: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Band-limited resampling by truncating or zero-padding the spectrum.

    Segments are a few seconds long, so one FFT per segment is cheap. The FFT treats the
    segment as periodic, which can smear a little energy across its two ends; the edge fades
    applied afterwards hide it. Engines normally emit the assembly rate, so this is a fallback.
    """
    if src_rate == dst_rate or len(x) == 0:
        return x
    n_out = max(1, round(len(x) * dst_rate / src_rate))
    spectrum = np.fft.rfft(x)
    bins = n_out // 2 + 1
    if len(spectrum) >= bins:
        spectrum = spectrum[:bins]
    else:
        spectrum = np.pad(spectrum, (0, bins - len(spectrum)))
    return (np.fft.irfft(spectrum, n_out) * (n_out / len(x))).astype(np.float32)


def decode_wav(wav: bytes, sample_rate: int) -> np.ndarray:
    """Decode WAV bytes to mono float32 at ``sample_rate`` (channels are averaged)."""
    data, rate = sf.read(io.BytesIO(wav), dtype="float32", always_2d=True)
    return resample(data.mean(axis=1, dtype=np.float32), int(rate), sample_rate)


def _apply_fades(x: np.ndarray, fade: int) -> None:
    n = min(fade, len(x) // 2)
    if n == 0:
        return
    ramp = np.linspace(0.0, 1.0, n, endpoint=False, dtype=np.float32)
    x[:n] *= ramp
    x[len(x) - n :] *= ramp[::-1]


def _chunks(
    segments: Sequence[AssemblyItem], sample_rate: int, timings: list[SegmentTiming]
) -> Iterator[np.ndarray]:
    """Yield the track as (speech, pause) chunks, appending each segment's timing."""
    if not segments:
        raise ValueError("a chapter needs at least one segment")
    fade = ms_to_samples(FADE_MS, sample_rate)
    pos = 0
    for item in segments:
        if item.wav is None:
            speech = np.zeros(ms_to_samples(item.fallback_ms, sample_rate), dtype=np.float32)
        else:
            speech = decode_wav(item.wav, sample_rate)
            _apply_fades(speech, fade)
        start = pos
        pos += len(speech)
        timings.append(
            SegmentTiming(
                idx=item.idx,
                para_idx=item.para_idx,
                kind=item.kind,
                text=item.text_display,
                start_ms=samples_to_ms(start, sample_rate),
                end_ms=samples_to_ms(pos, sample_rate),
                failed=item.wav is None,
            )
        )
        pause = np.zeros(ms_to_samples(item.pause_after_ms, sample_rate), dtype=np.float32)
        pos += len(pause)
        yield speech
        yield pause


def assemble_pcm(segments: Sequence[AssemblyItem], *, sample_rate: int) -> AssembledAudio:
    timings: list[SegmentTiming] = []
    parts = list(_chunks(segments, sample_rate, timings))
    return AssembledAudio(pcm=np.concatenate(parts), sample_rate=sample_rate, timings=timings)


@dataclass(frozen=True)
class WrittenTrack:
    path: Path
    samples: int
    sample_rate: int
    timings: list[SegmentTiming]

    @property
    def duration_ms(self) -> int:
        return samples_to_ms(self.samples, self.sample_rate)

    @property
    def failed_idx(self) -> list[int]:
        return [t.idx for t in self.timings if t.failed]


def write_pcm(segments: Sequence[AssemblyItem], path: Path, *, sample_rate: int) -> WrittenTrack:
    """Stream the track to ``path`` (mono 32-bit float WAV), one segment at a time."""
    timings: list[SegmentTiming] = []
    samples = 0
    with sf.SoundFile(
        path, "w", samplerate=sample_rate, channels=1, subtype="FLOAT", format="WAV"
    ) as out:
        for chunk in _chunks(segments, sample_rate, timings):
            out.write(chunk)
            samples += len(chunk)
    return WrittenTrack(path=path, samples=samples, sample_rate=sample_rate, timings=timings)
