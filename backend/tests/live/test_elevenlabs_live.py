"""One real ElevenLabs request with the default voice ("Nhật Phong", eleven_v4).

Costs ~25 credits (one sentence < 60 characters at ~0.4 credit/char). Run with
``make test-live``; the key comes from ``ELEVENLABS_API_KEY`` or ``backend/.env``.
"""

from __future__ import annotations

import numpy as np
import pytest
from prometheus_client import REGISTRY
from pydantic import SecretStr

from app.tts.base import VoiceState
from app.tts.elevenlabs import ElevenLabsEngine
from app.voices.service import ELEVENLABS_PRESET_PARAMS

pytestmark = pytest.mark.live

TEXT = "Xin chào, đây là giọng đọc thử của Kioku."


def credits_billed(model: str) -> float:
    """Total of the kioku_tts_credits counter (provider credits billed) for ``model``."""
    labels = {"engine": "elevenlabs", "model": model}
    return REGISTRY.get_sample_value("kioku_tts_credits_total", labels) or 0.0


def test_synthesizes_one_vietnamese_sentence(elevenlabs_live_key: str) -> None:
    assert len(TEXT) < 60
    engine = ElevenLabsEngine(SecretStr(elevenlabs_live_key), max_attempts=2)
    engine.load("cpu")
    model = ELEVENLABS_PRESET_PARAMS["model_id"]
    before = credits_billed(model)
    try:
        (audio,) = engine.synthesize(
            [TEXT], VoiceState(voice_key="live", params=dict(ELEVENLABS_PRESET_PARAMS))
        )
    finally:
        engine.close()
    credits = credits_billed(model) - before

    seconds = audio.shape[0] / engine.sample_rate
    ms_per_char = seconds * 1000 / len(TEXT)
    print(f"\naudio {seconds:.2f}s, {ms_per_char:.0f} ms/char, {credits:g} credits")
    assert audio.dtype == np.float32
    assert 20 <= ms_per_char <= 250  # inside SynthHandler's anomaly bounds
    assert float(np.max(np.abs(audio))) > 0.01  # not silence
    assert 0 < credits <= len(TEXT)
