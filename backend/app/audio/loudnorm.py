"""Two-pass EBU R128 normalization with ffmpeg ``loudnorm``.

Pass 1 measures the whole chapter; pass 2 feeds the measurements back with ``linear=true`` so a
single static gain is applied whenever the true-peak and LRA targets allow it (ffmpeg falls back
to its dynamic mode otherwise). Pass 2 is a filter string that ``encode_m4a`` runs in the same
ffmpeg invocation as the AAC encoder.

``loudnorm`` works at 192 kHz internally, so the chain ends with ``aresample`` back to the
assembly rate. Neither step changes the duration beyond a few samples.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

from app.audio.ffmpeg import AudioError, run_ffmpeg

# Below this the input is silence (or shorter than one 400 ms gating block): nothing to normalize.
_MIN_MEASURABLE_LUFS = -70.0
_JSON_BLOCK = re.compile(r"\{[^{}]*\}")


@dataclass(frozen=True)
class LoudnessTarget:
    integrated_lufs: float = -19.0  # mono spoken word
    true_peak_db: float = -1.5
    lra: float = 11.0


DEFAULT_TARGET = LoudnessTarget()


@dataclass(frozen=True)
class LoudnessMeasurement:
    input_i: float
    input_tp: float
    input_lra: float
    input_thresh: float
    target_offset: float


def _base(target: LoudnessTarget) -> str:
    return f"loudnorm=I={target.integrated_lufs}:TP={target.true_peak_db}:LRA={target.lra}"


def parse_loudnorm_report(stderr: str) -> dict[str, str]:
    """The JSON object ``loudnorm`` prints with ``print_format=json`` (the last one in stderr)."""
    blocks = _JSON_BLOCK.findall(stderr)
    if not blocks:
        raise AudioError("loudnorm printed no measurement")
    return json.loads(blocks[-1])


def measure_loudness(
    path: Path, target: LoudnessTarget = DEFAULT_TARGET
) -> LoudnessMeasurement | None:
    """Pass 1. Returns None when the input has no measurable loudness (e.g. all silence)."""
    af = f"{_base(target)}:print_format=json"
    stderr = run_ffmpeg(["-i", path, "-map", "0:a:0", "-af", af, "-f", "null", "-"])
    report = parse_loudnorm_report(stderr)
    m = LoudnessMeasurement(
        input_i=float(report["input_i"]),
        input_tp=float(report["input_tp"]),
        input_lra=float(report["input_lra"]),
        input_thresh=float(report["input_thresh"]),
        target_offset=float(report["target_offset"]),
    )
    if not math.isfinite(m.input_i) or m.input_i < _MIN_MEASURABLE_LUFS:
        return None
    return m


def loudnorm_filter(target: LoudnessTarget, measured: LoudnessMeasurement, sample_rate: int) -> str:
    """Pass 2 filter chain: apply the measured correction, then return to ``sample_rate``."""
    return (
        f"{_base(target)}"
        f":measured_I={measured.input_i}:measured_TP={measured.input_tp}"
        f":measured_LRA={measured.input_lra}:measured_thresh={measured.input_thresh}"
        f":offset={measured.target_offset}:linear=true:print_format=none"
        f",aresample={sample_rate}"
    )
