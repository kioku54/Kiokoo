"""Content-addressed keys for audio caching (architecture Part II §6).

::

    voice_key   = hash(voice_id, engine, engine_version, voice.params)
    segment_key = hash(voice_key, text_tts)                    -> cache/segments/{segment_key}.wav
    chapter_key = hash([segment_key, pause_after_ms] in order) -> audio/.../{chapter_key[:8]}.m4a

Every key is the lowercase sha256 hex digest (64 chars) of ``"v1|<kind>|" + canonical_json(...)``.
The ``v1`` prefix versions the scheme: changing the hashed material requires a new prefix,
which deliberately invalidates every cached file instead of reusing audio by mistake.

``canonical_json`` makes ``params`` hashing independent of key order and of int/float spelling
(``1`` and ``1.0`` hash the same; ``-0.0`` equals ``0``); NaN and infinity are rejected.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

KEY_SCHEME_VERSION = "v1"


def _canonical(value: Any) -> Any:
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite float cannot be hashed: {value!r}")
        return int(value) if value.is_integer() else value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"mapping keys must be str, got {type(key).__name__}")
            out[key] = _canonical(item)
        return out
    if isinstance(value, list | tuple):
        return [_canonical(item) for item in value]
    raise TypeError(f"unsupported type for canonical JSON: {type(value).__name__}")


def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, no spaces, UTF-8 text, normalized numbers."""
    return json.dumps(
        _canonical(obj),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _digest(kind: str, payload: Any) -> str:
    material = f"{KEY_SCHEME_VERSION}|{kind}|{canonical_json(payload)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def voice_key(
    voice_id: str | UUID,
    engine: str,
    engine_version: str,
    params: Mapping[str, Any],
) -> str:
    """Key of one voice rendered by one engine version with given parameters."""
    return _digest("voice", [str(voice_id), engine, engine_version, params])


def segment_key(voice_key: str, text_tts: str) -> str:
    """Key of the WAV of ``text_tts`` spoken with ``voice_key``."""
    return _digest("segment", [voice_key, text_tts])


def chapter_key(items: Sequence[tuple[str, int]]) -> str:
    """Key of an assembled chapter: ordered ``(segment_key, pause_after_ms)`` pairs."""
    payload: list[list[str | int]] = []
    for key, pause in items:
        if isinstance(pause, bool) or not isinstance(pause, int):
            raise TypeError("pause_after_ms must be an int")
        payload.append([key, pause])
    return _digest("chapter", payload)
