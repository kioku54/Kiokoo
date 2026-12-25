"""Encode a chapter to AAC-LC 64 kbps mono ``.m4a`` (architecture Part II §2, gap G13).

Sample rate: 24 kHz by default. TTS engines emit 24 kHz, so nothing is resampled, speech has
no content above 12 kHz, and AAC-LC at 24 kHz is played natively by AVPlayer and ExoPlayer.

Priming (G13): the AAC encoder prepends 1024 samples of priming (42.7 ms at 24 kHz). ffmpeg's
MP4 muxer writes an edit list that skips them and trims the end padding, and decoders that
honor it (ffmpeg, AVPlayer, ExoPlayer) return exactly the input timeline. The measured offset is
therefore 0 and ``ENCODER_OFFSET_MS`` is 0; ``measure_encoder_offset_ms`` re-measures it (a unit
test pins the constant to the measurement). Without the edit list the offset would be the full
priming delay.

``-movflags +faststart`` puts ``moov`` before ``mdat`` so playback starts without fetching the
file tail. Metadata and encoder version strings are stripped (``bitexact``) so the same input
gives byte-identical output with the same ffmpeg build.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

from app.audio.ffmpeg import decode_pcm, run_ffmpeg

DEFAULT_SAMPLE_RATE = 24_000
AAC_BITRATE = "64k"
AAC_FRAME_SAMPLES = 1024
SUPPORTED_SAMPLE_RATES = frozenset({16_000, 22_050, 24_000, 32_000, 44_100, 48_000})

# Shift applied to every timing so it matches the decoded audio (see module docstring).
ENCODER_OFFSET_MS = 0


def aac_frame_ms(sample_rate: int) -> float:
    return AAC_FRAME_SAMPLES * 1000 / sample_rate


def encode_m4a(src: Path, dst: Path, *, sample_rate: int, audio_filter: str | None = None) -> None:
    """Encode ``src`` (any audio ffmpeg reads) to ``dst``, optionally through ``audio_filter``."""
    if sample_rate not in SUPPORTED_SAMPLE_RATES:
        raise ValueError(f"unsupported AAC sample rate: {sample_rate}")
    args: list[str | Path] = ["-y", "-i", src, "-map", "0:a:0"]
    if audio_filter:
        args += ["-af", audio_filter]
    args += [
        "-ac", "1",
        "-ar", str(sample_rate),
        "-c:a", "aac",
        "-profile:a", "aac_low",
        "-b:a", AAC_BITRATE,
        "-map_metadata", "-1",
        "-fflags", "+bitexact",
        "-flags:a", "+bitexact",
        "-movflags", "+faststart",
        "-f", "mp4",
        dst,
    ]  # fmt: skip
    run_ffmpeg(args)


def _lag(reference: np.ndarray, decoded: np.ndarray) -> int:
    """Lag (samples) of ``decoded`` relative to ``reference``, by FFT cross-correlation."""
    n = len(reference) + len(decoded)
    size = 1 << (n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(decoded, size) * np.conj(np.fft.rfft(reference, size)), size)
    lag = int(np.argmax(corr))
    return lag - size if lag > size // 2 else lag


def measure_encoder_offset_ms(sample_rate: int = DEFAULT_SAMPLE_RATE) -> float:
    """Encode a tone burst, decode it back and return how late the decoded audio is (ms)."""
    rng = np.random.default_rng(0)
    signal = np.zeros(2 * sample_rate, dtype=np.float32)
    burst = slice(sample_rate // 2, sample_rate // 2 + sample_rate // 5)
    signal[burst] = 0.5 * rng.standard_normal(burst.stop - burst.start).astype(np.float32)
    with tempfile.TemporaryDirectory(prefix="kioku-offset-") as tmp:
        src, dst = Path(tmp, "in.wav"), Path(tmp, "out.m4a")
        sf.write(src, signal, sample_rate, subtype="FLOAT")
        encode_m4a(src, dst, sample_rate=sample_rate)
        decoded = decode_pcm(dst, sample_rate)
    return _lag(signal, decoded) * 1000 / sample_rate
