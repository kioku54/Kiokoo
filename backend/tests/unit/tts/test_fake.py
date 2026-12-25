from __future__ import annotations

import numpy as np
import pytest

from app.tts.base import EngineError, TTSEngine, Voice
from app.tts.fake import GLITCH_FACTOR, FakeEngine
from app.tts.registry import UnknownEngineError, engine_names, get_engine, register_engine

TEXT = "Xin chào, đây là một câu thử nghiệm."


def _state(**params: object):
    return FakeEngine().prepare_voice(Voice(voice_key="v", params=params))


def test_satisfies_protocol() -> None:
    engine = FakeEngine()
    assert isinstance(engine, TTSEngine)
    assert (engine.name, engine.sample_rate) == ("fake", 24_000)


def test_deterministic() -> None:
    engine = FakeEngine()
    a = engine.synthesize([TEXT], _state(seed=3))[0]
    b = FakeEngine().synthesize([TEXT], _state(seed=3))[0]
    assert a.dtype == np.float32 and a.ndim == 1
    np.testing.assert_array_equal(a, b)


def test_seed_and_text_change_samples() -> None:
    engine = FakeEngine()
    base = engine.synthesize([TEXT], _state(seed=0))[0]
    other_seed = engine.synthesize([TEXT], _state(seed=1))[0]
    other_text = engine.synthesize([TEXT[:-1] + "!"], _state(seed=0))[0]
    assert base.shape == other_seed.shape == other_text.shape
    assert not np.array_equal(base, other_seed)
    assert not np.array_equal(base, other_text)


def test_duration_proportional_to_length() -> None:
    engine = FakeEngine()
    short, long = engine.synthesize(["a" * 14, "a" * 70], _state())
    assert short.shape[0] == 24_000  # 14 chars at 14 chars/s = 1 s
    assert long.shape[0] == 5 * 24_000
    (fast,) = engine.synthesize(["a" * 28], _state(chars_per_second=28))
    assert fast.shape[0] == 24_000
    assert np.max(np.abs(long)) <= 1.0


def test_fail_if_contains() -> None:
    engine = FakeEngine()
    with pytest.raises(EngineError):
        engine.synthesize(["ok", "boom here"], _state(fail_if_contains="boom"))


def test_synth_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr("app.tts.fake.time.sleep", slept.append)
    engine = FakeEngine()
    (delayed,) = engine.synthesize([TEXT], _state(synth_delay_s=0.25))
    engine.synthesize([TEXT], _state())
    assert slept == [0.25]  # once per call, only when asked
    (plain,) = engine.synthesize([TEXT], _state())
    assert np.array_equal(delayed, plain)


def test_glitch_only_for_listed_seeds() -> None:
    engine = FakeEngine()
    text = "glitch " + "a" * 7
    (glitched,) = engine.synthesize([text], _state(glitch_if_contains="glitch", glitch_seeds=[0]))
    (clean,) = engine.synthesize(
        [text], _state(seed=1, glitch_if_contains="glitch", glitch_seeds=[0])
    )
    assert glitched.shape[0] == GLITCH_FACTOR * clean.shape[0]


def test_registry() -> None:
    assert "fake" in engine_names()
    engine = get_engine("fake")
    assert isinstance(engine, FakeEngine)
    assert get_engine("fake") is not engine
    with pytest.raises(UnknownEngineError):
        get_engine("nope")
    with pytest.raises(ValueError):
        register_engine("fake", FakeEngine)
