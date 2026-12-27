from __future__ import annotations

import re
import struct
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.audio.encode import (
    AAC_FRAME_SAMPLES,
    ENCODER_OFFSET_MS,
    encode_m4a,
    measure_encoder_offset_ms,
)
from app.audio.ffmpeg import AudioError, decoded_samples, run_ffmpeg
from app.audio.loudnorm import (
    DEFAULT_TARGET,
    LoudnessTarget,
    loudnorm_filter,
    measure_loudness,
    parse_ebur128_summary,
    parse_loudnorm_report,
)
from tests.unit.audio.helpers import SR, tone


def top_level_boxes(data: bytes) -> list[str]:
    """Types of the top-level ISO BMFF boxes, in file order."""
    boxes: list[str] = []
    pos = 0
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos : pos + 8])
        if size == 1:
            (size,) = struct.unpack(">Q", data[pos + 8 : pos + 16])
        elif size == 0:
            size = len(data) - pos
        assert size >= 8, f"corrupt box at {pos}"
        boxes.append(kind.decode("latin-1"))
        pos += size
    assert pos == len(data)
    return boxes


def stream_info(path: Path) -> str:
    """ffmpeg's description line of the first audio stream."""
    stderr = run_ffmpeg(["-i", path, "-f", "null", "-"])
    match = re.search(r"Stream #0:0.*Audio: .*", stderr)
    assert match, stderr
    return match.group(0)


def integrated_lufs(path: Path) -> float:
    stderr = run_ffmpeg(["-i", path, "-af", "ebur128=framelog=quiet", "-f", "null", "-"])
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", stderr)[-1])


def speechlike(seconds_each: float = 1.5, n: int = 12, amp_scale: float = 1.0) -> np.ndarray:
    rng = np.random.default_rng(1)
    parts = []
    for _ in range(n):
        amp = amp_scale * rng.uniform(0.2, 0.7)
        parts += [tone(seconds_each, freq=rng.uniform(150, 300), amp=amp), np.zeros(SR // 3)]
    return np.concatenate(parts).astype(np.float32)


def write_wav(path: Path, x: np.ndarray) -> Path:
    sf.write(path, x, SR, subtype="FLOAT")
    return path


def normalized_m4a(tmp_path: Path, x: np.ndarray, target: LoudnessTarget = DEFAULT_TARGET) -> Path:
    src = write_wav(tmp_path / "in.wav", x)
    measured = measure_loudness(src, target)
    assert measured is not None
    dst = tmp_path / "out.m4a"
    encode_m4a(src, dst, sample_rate=SR, audio_filter=loudnorm_filter(target, measured, SR))
    return dst


@pytest.mark.parametrize("sample_rate", [24_000, 44_100])
def test_measured_encoder_offset_matches_constant(sample_rate: int) -> None:
    assert measure_encoder_offset_ms(sample_rate) == pytest.approx(ENCODER_OFFSET_MS, abs=1)


def test_m4a_is_aac_lc_mono_64k_faststart(tmp_path: Path) -> None:
    src = write_wav(tmp_path / "in.wav", speechlike())
    dst = tmp_path / "out.m4a"
    encode_m4a(src, dst, sample_rate=SR)
    info = stream_info(dst)
    assert "aac (LC)" in info and "24000 Hz" in info and "mono" in info, info
    kbps = int(re.search(r"(\d+) kb/s", info).group(1))  # type: ignore[union-attr]
    assert 56 <= kbps <= 72, info
    boxes = top_level_boxes(dst.read_bytes())
    assert boxes[0] == "ftyp"
    assert boxes.index("moov") < boxes.index("mdat"), boxes


def test_encode_is_byte_deterministic(tmp_path: Path) -> None:
    src = write_wav(tmp_path / "in.wav", speechlike(n=3))
    encode_m4a(src, tmp_path / "a.m4a", sample_rate=SR)
    encode_m4a(src, tmp_path / "b.m4a", sample_rate=SR)
    assert (tmp_path / "a.m4a").read_bytes() == (tmp_path / "b.m4a").read_bytes()


def test_encode_rejects_odd_sample_rate(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        encode_m4a(tmp_path / "x.wav", tmp_path / "x.m4a", sample_rate=11_025)


@pytest.mark.parametrize("amp_scale", [1.0, 0.03], ids=["loud", "quiet"])
def test_loudnorm_hits_target(tmp_path: Path, amp_scale: float) -> None:
    dst = normalized_m4a(tmp_path, speechlike(amp_scale=amp_scale))
    assert integrated_lufs(dst) == pytest.approx(DEFAULT_TARGET.integrated_lufs, abs=1.0)


def test_loudnorm_target_is_configurable(tmp_path: Path) -> None:
    target = LoudnessTarget(integrated_lufs=-23.0)
    dst = normalized_m4a(tmp_path, speechlike(), target)
    assert integrated_lufs(dst) == pytest.approx(-23.0, abs=1.0)


def test_loudnorm_keeps_duration(tmp_path: Path) -> None:
    x = speechlike()
    src = write_wav(tmp_path / "in.wav", x)
    measured = measure_loudness(src)
    assert measured is not None
    out = tmp_path / "out.wav"
    run_ffmpeg(["-i", src, "-af", loudnorm_filter(DEFAULT_TARGET, measured, SR), "-y", out])
    assert sf.info(str(out)).samplerate == SR
    assert abs(sf.info(str(out)).frames - len(x)) < AAC_FRAME_SAMPLES
    assert abs(decoded_samples(normalized_m4a(tmp_path, x), SR) - len(x)) < AAC_FRAME_SAMPLES


def test_silence_is_not_measurable(tmp_path: Path) -> None:
    assert measure_loudness(write_wav(tmp_path / "s.wav", np.zeros(5 * SR))) is None


@pytest.mark.parametrize("amp_scale", [1.0, 0.03], ids=["loud", "quiet"])
def test_ebur128_measurement_matches_loudnorm_pass1(tmp_path: Path, amp_scale: float) -> None:
    """Pass 1 uses ebur128 (about 5x faster); it must agree with loudnorm's own measurement."""
    src = write_wav(tmp_path / "in.wav", speechlike(amp_scale=amp_scale))
    measured = measure_loudness(src)
    assert measured is not None
    af = f"loudnorm=I={DEFAULT_TARGET.integrated_lufs}:print_format=json"
    report = parse_loudnorm_report(run_ffmpeg(["-i", src, "-af", af, "-f", "null", "-"]))
    assert measured.input_i == pytest.approx(float(report["input_i"]), abs=0.3)
    assert measured.input_thresh == pytest.approx(float(report["input_thresh"]), abs=0.3)
    assert measured.input_lra == pytest.approx(float(report["input_lra"]), abs=1.0)
    assert measured.input_tp == pytest.approx(float(report["input_tp"]), abs=0.5)


def test_loudnorm_pass2_stays_linear_and_under_true_peak(tmp_path: Path) -> None:
    dst = normalized_m4a(tmp_path, speechlike())
    stderr = run_ffmpeg(["-i", dst, "-af", "ebur128=peak=true:framelog=quiet", "-f", "null", "-"])
    out = parse_ebur128_summary(stderr)
    assert out.input_i == pytest.approx(DEFAULT_TARGET.integrated_lufs, abs=1.0)
    # AAC adds a little overshoot on top of the target true peak.
    assert out.input_tp <= DEFAULT_TARGET.true_peak_db + 1.0


def test_parse_ebur128_summary() -> None:
    stderr = """[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:         -20.2 LUFS
    Threshold: -30.3 LUFS

  Loudness range:
    LRA:         8.7 LU
    Threshold: -40.4 LUFS
    LRA low:   -25.8 LUFS
    LRA high:  -17.1 LUFS

  True peak:
    Peak:       -6.1 dBFS
"""
    m = parse_ebur128_summary(stderr)
    assert (m.input_i, m.input_thresh, m.input_lra, m.input_tp) == (-20.2, -30.3, 8.7, -6.1)
    with pytest.raises(AudioError):
        parse_ebur128_summary("no summary here")
