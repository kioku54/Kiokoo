"""Synthetic audio for the audio tests (pure numpy, no TTS)."""

from __future__ import annotations

import io

import numpy as np
import soundfile as sf

from app.audio.concat import AssemblyItem
from app.textnorm.segmenter import SegmentKind

SR = 24_000


def tone(
    seconds: float, *, freq: float = 220.0, amp: float = 0.4, sample_rate: int = SR
) -> np.ndarray:
    """Speech-ish test signal: two partials with a 4 Hz amplitude envelope."""
    t = np.arange(round(seconds * sample_rate)) / sample_rate
    envelope = 0.6 + 0.4 * np.sin(2 * np.pi * 4 * t)
    x = np.sin(2 * np.pi * freq * t) + 0.5 * np.sin(2 * np.pi * 2.7 * freq * t)
    return (amp / 1.5 * envelope * x).astype(np.float32)


def wav_bytes(x: np.ndarray, sample_rate: int = SR, subtype: str = "PCM_16") -> bytes:
    buf = io.BytesIO()
    sf.write(buf, x, sample_rate, format="WAV", subtype=subtype)
    return buf.getvalue()


def item(
    idx: int,
    *,
    para: int = 0,
    kind: SegmentKind = "body",
    text: str | None = None,
    seconds: float = 1.0,
    pause_ms: int = 250,
    wav: bytes | None = b"",
    fallback_ms: int = 1000,
    freq: float = 220.0,
    amp: float = 0.4,
) -> AssemblyItem:
    """An assembly item with a generated tone; pass ``wav=None`` for a failed segment."""
    if wav == b"":
        wav = wav_bytes(tone(seconds, freq=freq, amp=amp))
    return AssemblyItem(
        idx=idx,
        para_idx=para,
        kind=kind,
        text_display=f"Câu số {idx}." if text is None else text,
        pause_after_ms=pause_ms,
        wav=wav,
        fallback_ms=fallback_ms,
    )
