"""Chapter audio assembly: concat, loudness normalization, AAC encoding, timings (stage 6)."""

from app.audio.anomaly import estimate_duration_ms, is_anomalous
from app.audio.concat import (
    AssembledAudio,
    AssemblyItem,
    SegmentTiming,
    WrittenTrack,
    assemble_pcm,
    write_pcm,
)
from app.audio.encode import DEFAULT_SAMPLE_RATE, ENCODER_OFFSET_MS
from app.audio.ffmpeg import AudioError
from app.audio.loudnorm import DEFAULT_TARGET, LoudnessTarget
from app.audio.pipeline import AssemblyStats, ChapterAudio, build_chapter_audio
from app.audio.timings import build_timings, timings_json_bytes

__all__ = [
    "DEFAULT_SAMPLE_RATE",
    "DEFAULT_TARGET",
    "ENCODER_OFFSET_MS",
    "AssembledAudio",
    "AssemblyItem",
    "AssemblyStats",
    "AudioError",
    "ChapterAudio",
    "LoudnessTarget",
    "SegmentTiming",
    "WrittenTrack",
    "assemble_pcm",
    "build_chapter_audio",
    "build_timings",
    "estimate_duration_ms",
    "is_anomalous",
    "timings_json_bytes",
    "write_pcm",
]
