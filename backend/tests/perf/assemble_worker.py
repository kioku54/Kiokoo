"""Assemble one synthetic chapter in a clean process and print its costs as JSON.

``python -m tests.perf.assemble_worker MINUTES SEGMENTS [stream|inmemory]``

Runs the same steps as :func:`app.audio.pipeline.build_chapter_audio` (timed one by one) on
PCM16 24 kHz WAVs held in memory like the ``assemble_chapter`` handler holds its downloads.
Peak RSS of this process and of its ffmpeg children come from ``getrusage``.

``stream`` (default) is the pipeline as it is (:func:`write_pcm`); ``inmemory`` is the
previous pipeline (:func:`assemble_pcm` then one ``sf.write``), kept for the before/after.
"""

import json
import sys
import tempfile
import time
from pathlib import Path

import soundfile as sf

from app.audio.concat import AssemblyItem, assemble_pcm, samples_to_ms, write_pcm
from app.audio.encode import encode_m4a
from app.audio.ffmpeg import decoded_samples
from app.audio.loudnorm import DEFAULT_TARGET, loudnorm_filter, measure_loudness
from app.audio.timings import build_timings
from tests.perf.stats import maxrss_mb
from tests.perf.synthetic import SAMPLE_RATE, wav_bytes


def main(minutes: float, segments: int, mode: str = "stream") -> dict[str, float]:
    per = minutes * 60 / segments
    rss_start = maxrss_mb()
    wavs = [wav_bytes(per, offset=i * 7919) for i in range(segments)]
    rss_wavs = maxrss_mb()
    items = [
        AssemblyItem(
            idx=i,
            para_idx=i // 4,
            kind="body",
            text_display=f"Câu số {i}.",
            pause_after_ms=250 if i % 4 else 600,
            wav=wav,
            fallback_ms=0,
        )
        for i, wav in enumerate(wavs)
    ]
    out: dict[str, float] = {}
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp, "chapter.wav"), Path(tmp, "chapter.m4a")
        t = time.perf_counter()
        if mode == "inmemory":
            assembled = assemble_pcm(items, sample_rate=SAMPLE_RATE)
            sf.write(src, assembled.pcm, SAMPLE_RATE, subtype="FLOAT")
            timings = assembled.timings
        else:
            timings = write_pcm(items, src, sample_rate=SAMPLE_RATE).timings
        out["concat_write_wav_s"] = time.perf_counter() - t
        rss_concat = maxrss_mb()
        out["float_wav_mib"] = src.stat().st_size / 2**20
        t = time.perf_counter()
        measured = measure_loudness(src, DEFAULT_TARGET)
        out["loudnorm_measure_s"] = time.perf_counter() - t
        assert measured is not None
        t = time.perf_counter()
        encode_m4a(
            src,
            dst,
            sample_rate=SAMPLE_RATE,
            audio_filter=loudnorm_filter(DEFAULT_TARGET, measured, SAMPLE_RATE),
        )
        out["encode_s"] = time.perf_counter() - t
        out["m4a_mib"] = dst.stat().st_size / 2**20
        t = time.perf_counter()
        duration_ms = samples_to_ms(decoded_samples(dst, SAMPLE_RATE), SAMPLE_RATE)
        out["decode_count_s"] = time.perf_counter() - t
    t = time.perf_counter()
    build_timings(timings, chapter_id="c", chapter_key="k", duration_ms=duration_ms, offset_ms=0)
    out["timings_s"] = time.perf_counter() - t
    out["total_s"] = sum(v for k, v in out.items() if k.endswith("_s"))
    out["audio_min"] = duration_ms / 60_000
    out["wav_input_mib"] = sum(len(w) for w in wavs) / 2**20
    out["rss_start_mib"] = rss_start
    out["rss_after_downloads_mib"] = rss_wavs
    out["rss_after_concat_mib"] = rss_concat
    out["rss_peak_mib"] = maxrss_mb()
    out["ffmpeg_peak_rss_mib"] = maxrss_mb(__import__("resource").RUSAGE_CHILDREN)
    return out


if __name__ == "__main__":
    result = main(float(sys.argv[1]), int(sys.argv[2]), *sys.argv[3:4])
    print(json.dumps({k: round(v, 3) for k, v in result.items()}))
