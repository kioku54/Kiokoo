"""EBU R128 normalization: ``ebur128`` measurement, then ``loudnorm`` in linear mode.

Pass 1 measures the whole chapter with the ``ebur128`` filter (integrated loudness, its gating
threshold, loudness range and true peak). Pass 2 feeds those measurements to ``loudnorm`` with
``linear=true`` so a single static gain is applied whenever the true-peak and LRA targets allow
it (ffmpeg falls back to its dynamic mode otherwise). Pass 2 is a filter string that
``encode_m4a`` runs in the same ffmpeg invocation as the AAC encoder.

Why ``ebur128`` for pass 1 (perf report §3.4, R2): a ``loudnorm`` measurement pass resamples
to 192 kHz and runs the whole limiter only to print the same four numbers, and took ~77% of a
chapter's assembly (22.6 s on 21 minutes, vs 4.1 s for ``ebur128=peak=true``). Both implement
BS.1770: on the same audio they agree within 0.1 LU (I), 0.2 LU (LRA) and 0.1 dB (true peak).
``loudnorm``'s ``target_offset`` has no ``ebur128`` equivalent; it only matters if pass 2 falls
back to dynamic mode, where 0 leaves the result within a few tenths of a LU of the target.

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
# The summary ``ebur128`` logs at the end (the last one in stderr).
_EBUR128_SUMMARY = re.compile(
    r"Integrated loudness:\s*I:\s*(?P<i>\S+) LUFS\s*Threshold:\s*(?P<thresh>\S+) LUFS"
    r"\s*Loudness range:\s*LRA:\s*(?P<lra>\S+) LU.*?"
    r"True peak:\s*Peak:\s*(?P<tp>\S+) dBFS",
    re.DOTALL,
)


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
    # Used to cross-check the ebur128 measurement against loudnorm's own (tests).
    """The JSON object ``loudnorm`` prints with ``print_format=json`` (the last one in stderr)."""
    blocks = _JSON_BLOCK.findall(stderr)
    if not blocks:
        raise AudioError("loudnorm printed no measurement")
    return json.loads(blocks[-1])


def parse_ebur128_summary(stderr: str) -> LoudnessMeasurement:
    """The measurement in the summary ``ebur128=peak=true`` prints (the last one in stderr)."""
    found = list(_EBUR128_SUMMARY.finditer(stderr))
    if not found:
        raise AudioError("ebur128 printed no summary")
    m = found[-1]
    try:
        return LoudnessMeasurement(
            input_i=float(m["i"]),
            input_tp=float(m["tp"]),
            input_lra=float(m["lra"]),
            input_thresh=float(m["thresh"]),
            target_offset=0.0,
        )
    except ValueError as exc:
        raise AudioError(f"unreadable ebur128 summary: {m.group(0)!r}") from exc


def measure_loudness(
    path: Path, target: LoudnessTarget = DEFAULT_TARGET
) -> LoudnessMeasurement | None:
    """Pass 1. Returns None when the input has no measurable loudness (e.g. all silence).

    ``target`` is not needed to measure; it is kept so callers don't depend on the method.
    """
    del target
    af = "ebur128=peak=true:framelog=quiet"
    stderr = run_ffmpeg(["-i", path, "-map", "0:a:0", "-af", af, "-f", "null", "-"])
    m = parse_ebur128_summary(stderr)
    # ebur128 reports -70 LUFS (its absolute gate) for silence or audio under 400 ms.
    if not math.isfinite(m.input_i) or m.input_i <= _MIN_MEASURABLE_LUFS:
        return None
    if not math.isfinite(m.input_tp):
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
