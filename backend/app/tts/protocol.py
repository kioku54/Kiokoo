"""Wire contract between the dispatcher (worker-cpu) and the TTS endpoint (serverless GPU).

Both sides import these models, so the JSON shape is defined in exactly one place
(architecture Part II §4, implementation plan M1.6)::

    request  { engine, engine_version,
               voice: { voice_key, params, ref_audio_url|null, ref_transcript|null },
               items: [ { segment_key, text, put_url } ] }
    response { results: [ { segment_key, ok, duration_ms, error|null } ], chars, gpu_seconds }

Unknown fields are ignored on both sides so the dispatcher and the endpoint can be deployed
independently across additive changes.

Semantics:

* ``results`` has one entry per request item, in request order.
* ``ok=true`` means ``put_url`` now holds a WAV (PCM16 mono, engine sample rate) of the text.
  Because every WAV is written under its content-addressed ``segment_key``, resending the
  same batch is harmless (idempotent).
* ``duration_ms`` is the audio duration; it is also reported for ``anomalous_duration``
  failures, ``null`` when no audio was produced.
* ``chars`` counts the characters of ``ok`` items only; ``gpu_seconds`` is the wall time
  spent in ``synthesize`` (re-renders included), so ``chars / gpu_seconds`` is the
  engine's measured speed.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field


class VoiceSpec(BaseModel):
    voice_key: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    ref_audio_url: str | None = None
    ref_transcript: str | None = None


class SynthItem(BaseModel):
    segment_key: str = Field(min_length=1)
    text: str = Field(min_length=1)
    put_url: str = Field(min_length=1)


class SynthRequest(BaseModel):
    engine: str
    engine_version: str
    voice: VoiceSpec
    items: list[SynthItem] = Field(min_length=1)


class ItemResult(BaseModel):
    segment_key: str
    ok: bool
    duration_ms: int | None = None
    error: str | None = None


class SynthResponse(BaseModel):
    results: list[ItemResult]
    chars: int = Field(ge=0)
    gpu_seconds: float = Field(ge=0)


class SynthRequestError(Exception):
    """The endpoint could not process the request as a whole.

    ``retryable`` tells the dispatcher whether resending the same request may succeed
    (e.g. reference audio download failed) or not (e.g. engine version mismatch).
    """

    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable


# Request-level error codes.
ENGINE_MISMATCH = "engine_mismatch"
VOICE_UNAVAILABLE = "voice_unavailable"
INVALID_REQUEST = "invalid_request"
# Hosted engines (ElevenLabs): the account's credits are used up / the API key is missing or
# invalid. Never retryable: the render fails visibly until the user fixes the account.
QUOTA_EXCEEDED = "quota_exceeded"
AUTH_FAILED = "auth_failed"
# The engine's backend stayed unavailable (429/5xx/network) after the engine's own retries.
ENGINE_UNAVAILABLE = "engine_unavailable"

# Codes worth showing to the user when a render stops (see app.processing.status).
REQUEST_ERROR_CODES = (
    ENGINE_MISMATCH,
    VOICE_UNAVAILABLE,
    INVALID_REQUEST,
    QUOTA_EXCEEDED,
    AUTH_FAILED,
    ENGINE_UNAVAILABLE,
)

_LEADING_CODE = re.compile(r"^(?:[A-Za-z]+: )?([a-z_]+):")


def leading_error_code(text: str | None) -> str | None:
    """The request error code an error message starts with, after an optional exception name
    (``"PermanentJobError: quota_exceeded: ..."`` -> ``quota_exceeded``); None if unknown."""
    match = _LEADING_CODE.match(text or "")
    code = match.group(1) if match else None
    return code if code in REQUEST_ERROR_CODES else None


# Per-item error codes (``ItemResult.error`` starts with one of these).
ANOMALOUS_DURATION = "anomalous_duration"
SYNTHESIS_FAILED = "synthesis_failed"
TEXT_TOO_LONG = "text_too_long"
UPLOAD_FAILED = "upload_failed"
