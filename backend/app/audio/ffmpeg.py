"""Locate and run the ffmpeg binary.

Resolution order: ``Settings.ffmpeg_path`` (env ``FFMPEG_PATH``), ``ffmpeg`` on ``PATH`` (the
backend image installs it with apt), then the static binary shipped by the ``imageio-ffmpeg``
wheel (a dev dependency, so tests run on hosts without a system ffmpeg). ffprobe is never used.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from functools import cache
from pathlib import Path

import numpy as np

from app.core.config import get_settings

_CHUNK_BYTES = 1 << 20


class AudioError(RuntimeError):
    """An ffmpeg invocation failed or produced unusable output."""


@cache
def ffmpeg_exe() -> str:
    configured = get_settings().ffmpeg_path
    if configured:
        return configured
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
    except ImportError:
        raise AudioError("ffmpeg not found: set FFMPEG_PATH or install ffmpeg") from None
    return imageio_ffmpeg.get_ffmpeg_exe()


def run_ffmpeg(args: Sequence[str | Path]) -> str:
    """Run ffmpeg with ``args`` and return its stderr (where filters print their reports)."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", "-nostats", *map(str, args)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.splitlines()[-20:])
        raise AudioError(f"ffmpeg exited with {proc.returncode}:\n{tail}")
    return proc.stderr


def _decode_cmd(path: Path, sample_rate: int, sample_fmt: str) -> list[str]:
    return [
        ffmpeg_exe(),
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        sample_fmt,
        "-",
    ]


def decode_pcm(path: Path, sample_rate: int) -> np.ndarray:
    """Decode the first audio stream of ``path`` to mono float32 at ``sample_rate``.

    The decoder honors the MP4 edit list, as iOS AVPlayer and Android ExoPlayer do.
    """
    proc = subprocess.run(_decode_cmd(path, sample_rate, "f32le"), capture_output=True, check=False)
    if proc.returncode != 0:
        raise AudioError(f"decoding {path.name} failed: {proc.stderr.decode(errors='replace')}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def decoded_samples(path: Path, sample_rate: int) -> int:
    """Number of samples ``path`` decodes to, streamed so memory stays constant."""
    proc = subprocess.Popen(
        _decode_cmd(path, sample_rate, "s16le"), stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert proc.stdout is not None and proc.stderr is not None
    total = 0
    while chunk := proc.stdout.read(_CHUNK_BYTES):
        total += len(chunk)
    stderr = proc.stderr.read()
    if proc.wait() != 0:
        raise AudioError(f"decoding {path.name} failed: {stderr.decode(errors='replace')}")
    return total // 2
