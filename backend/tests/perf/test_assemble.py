"""Chapter assembly time and memory (T4 §4).

Each case runs :mod:`tests.perf.assemble_worker` in a fresh Python process so its peak RSS is
the assembly's alone. Cases: the Part II §2 chapter (21 min, 90 segments) with the streamed
pipeline and with the previous in-memory one, and a 2-hour TOC chapter (520 segments).
The segment download step of the handler is measured against MinIO separately.
"""

import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

import pytest

from app.core.storage import Storage
from app.jobs.handlers.assemble_chapter import _download
from tests.conftest import BACKEND_DIR
from tests.perf.synthetic import wav_bytes

pytestmark = [pytest.mark.perf, pytest.mark.integration]

CASES = {
    "chapter_21min_90seg_stream": (21, 90, "stream"),
    "chapter_21min_90seg_inmemory_before": (21, 90, "inmemory"),
    "chapter_120min_520seg_stream": (120, 520, "stream"),
}


@pytest.mark.parametrize("name", list(CASES))
def test_assemble(name: str, record: Callable[[str, dict[str, Any]], None]) -> None:
    minutes, segments, mode = CASES[name]
    proc = subprocess.run(
        [sys.executable, "-m", "tests.perf.assemble_worker", str(minutes), str(segments), mode],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    out["x_realtime"] = round(out["audio_min"] * 60 / out["total_s"], 1)
    out["s_per_audio_s"] = round(out["total_s"] / (out["audio_min"] * 60), 4)
    record(f"assemble.{name}", out)
    if mode == "stream":
        # Streamed: peak = interpreter + downloaded WAV bytes + about one decoded segment.
        assert out["rss_peak_mib"] < out["rss_start_mib"] + 2.5 * out["wav_input_mib"] + 150


async def test_download_segments(
    minio_storage: Storage, record: Callable[[str, dict[str, Any]], None]
) -> None:
    """The handler's parallel GET of 90 segment WAVs (21 min, 58 MiB) from MinIO."""
    keys = [f"cache/segments/perf-{i}.wav" for i in range(90)]
    body = wav_bytes(14.0)

    def upload() -> None:
        for key in keys:
            minio_storage.put_bytes(key, body, "audio/wav")

    await asyncio.to_thread(upload)
    out: dict[str, Any] = {"segments": len(keys), "mib": round(len(body) * len(keys) / 2**20, 1)}
    for workers in (4, 16):
        started = time.perf_counter()
        wavs = await asyncio.to_thread(_download, minio_storage, keys, workers)
        out[f"download_concurrency_{workers}_s"] = round(time.perf_counter() - started, 3)
        assert all(w is not None for w in wavs)
    record("assemble.download_90_segments", out)
