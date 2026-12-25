"""A deterministic stand-in engine for development and tests (runs on CPU, no model).

Each text becomes a low sine tone:

* duration = ``len(text) / chars_per_second`` (default 14 chars/s, roughly Vietnamese speech);
* frequency in ``[110, 330)`` Hz derived from a hash of the text;
* a little noise seeded by ``(params["seed"], text)``, so a different seed gives different
  (but equally deterministic) samples.

Test hooks, read from the voice params:

* ``chars_per_second``: overrides the speaking rate;
* ``fail_if_contains``: ``synthesize`` raises ``EngineError`` if any text contains it;
* ``glitch_if_contains``: texts containing it come out ``GLITCH_FACTOR`` times too long,
  only for the seeds listed in ``glitch_seeds`` (every seed if absent) — exercises the
  endpoint's anomalous-duration re-render;
* ``synth_delay_s``: every ``synthesize`` call sleeps this long first (simulated GPU time, so
  system tests can stop the dispatcher or the endpoint in the middle of a chapter).
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

import numpy as np

from app.tts.base import Audio, EngineError, Voice, VoiceState

DEFAULT_CHARS_PER_SECOND = 14.0
GLITCH_FACTOR = 5.0
_AMPLITUDE = 0.2
_NOISE = 0.005
_FADE_S = 0.01


def _text_hash(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")


class FakeEngine:
    name = "fake"
    version = "1"
    supports_clone = True

    def __init__(
        self,
        *,
        sample_rate: int = 24_000,
        max_chars: int = 400,
        chars_per_second: float = DEFAULT_CHARS_PER_SECOND,
    ) -> None:
        self.sample_rate = sample_rate
        self.max_chars = max_chars
        self.chars_per_second = chars_per_second
        self.device: str | None = None
        self.prepare_calls = 0

    def load(self, device: str) -> None:
        self.device = device

    def prepare_voice(self, voice: Voice) -> VoiceState:
        self.prepare_calls += 1
        ref_digest = hashlib.sha256(voice.ref_audio).hexdigest() if voice.ref_audio else None
        return VoiceState(voice_key=voice.voice_key, params=dict(voice.params), data=ref_digest)

    def synthesize(self, texts: list[str], voice: VoiceState) -> list[Audio]:
        params = voice.params
        needle = params.get("fail_if_contains")
        if needle and any(needle in t for t in texts):
            raise EngineError(f"fake failure: text contains {needle!r}")
        delay = float(params.get("synth_delay_s") or 0)
        if delay > 0:
            time.sleep(delay)
        return [self._render(text, params) for text in texts]

    def _render(self, text: str, params: Any) -> Audio:
        seed = int(params.get("seed") or 0)
        cps = float(params.get("chars_per_second", self.chars_per_second))
        seconds = len(text) / cps
        glitch = params.get("glitch_if_contains")
        glitch_seeds = params.get("glitch_seeds")
        if glitch and glitch in text and (glitch_seeds is None or seed in glitch_seeds):
            seconds *= GLITCH_FACTOR

        n = max(1, round(seconds * self.sample_rate))
        h = _text_hash(text)
        freq = 110.0 + (h % 220)
        t = np.arange(n, dtype=np.float64) / self.sample_rate
        audio = _AMPLITUDE * np.sin(2 * np.pi * freq * t)

        rng = np.random.default_rng([seed & 0xFFFFFFFF, h])
        audio += _NOISE * rng.standard_normal(n)

        fade = min(n // 2, int(_FADE_S * self.sample_rate))
        if fade:
            ramp = np.linspace(0.0, 1.0, fade)
            audio[:fade] *= ramp
            audio[-fade:] *= ramp[::-1]
        return audio.astype(np.float32)
