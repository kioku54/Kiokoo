"""The engine-agnostic TTS interface (architecture Part I §4).

Every model is wrapped in a ``TTSEngine``. Engines are plain synchronous objects: the
serverless endpoint loads one per process and calls it from a single thread at a time.

Per-call sampling settings (``seed``, ``temperature``, base speed, ...) live in
``VoiceState.params`` and are read by ``synthesize`` on every call, so the caller can
re-render a segment with a different seed by passing a copy of the state with new params
(see ``VoiceState.with_params``) without preparing the voice again.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

import numpy as np
import numpy.typing as npt

Audio = npt.NDArray[np.float32]
"""Mono float32 samples in ``[-1, 1]`` at the engine's ``sample_rate``."""


class EngineError(RuntimeError):
    """Raised by an engine when synthesis or voice preparation fails."""


class EngineRequestError(EngineError):
    """A failure of the whole request, not of particular texts (API quota used up, bad API key,
    provider down). The handler does not retry it item by item: it becomes a request-level
    ``SynthRequestError`` with ``code`` (a ``app.tts.protocol`` request error code), so the
    dispatcher waits (``retryable``) or fails the job visibly instead of turning every segment
    into silence."""

    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class Voice:
    """A voice as the engine receives it.

    ``voice_key`` identifies (voice, engine, engine_version, params) — see ``app.tts.keys``.
    ``ref_audio`` is the raw reference recording (any format ``soundfile`` reads) for cloned
    voices, ``None`` for presets.
    """

    voice_key: str
    params: Mapping[str, Any] = field(default_factory=dict)
    ref_audio: bytes | None = None
    ref_transcript: str | None = None


@dataclass(frozen=True, slots=True)
class VoiceState:
    """What ``prepare_voice`` returns: cheap to reuse across many ``synthesize`` calls.

    ``data`` is engine-specific (speaker embedding, processed reference audio, ...).
    """

    voice_key: str
    params: Mapping[str, Any] = field(default_factory=dict)
    data: Any = None

    def with_params(self, **overrides: Any) -> VoiceState:
        return replace(self, params={**self.params, **overrides})


@runtime_checkable
class TTSEngine(Protocol):
    name: str  # e.g. "vieneu-v3-turbo"
    version: str  # part of the audio cache key
    sample_rate: int
    max_chars: int  # maximum segment length
    supports_clone: bool

    def load(self, device: str) -> None: ...

    def prepare_voice(self, voice: Voice) -> VoiceState: ...

    def synthesize(self, texts: list[str], voice: VoiceState) -> list[Audio]: ...
