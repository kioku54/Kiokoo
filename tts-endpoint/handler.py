"""Process-level wiring of the TTS endpoint.

The batch logic is ``app.tts.handler`` (shared with the dispatcher's in-process client); this
module decides which engine the process runs and loads it exactly once.

Environment:

* ``TTS_ENGINE`` (default ``fake``): registry name of the engine. Real adapters register
  themselves when imported; list their modules in ``TTS_ENGINE_MODULES`` (comma-separated).
* ``TTS_DEVICE`` (default ``cpu``; ``cuda`` on the GPU image).
* ``TTS_MIN_MS_PER_CHAR`` / ``TTS_MAX_MS_PER_CHAR``: anomaly bounds (p1/p99 from the Phase 0
  benchmark for the real engine; defaults suit the fake engine).
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from functools import cache

from app.tts import handler as core
from app.tts.base import TTSEngine
from app.tts.handler import HandlerConfig, SynthHandler
from app.tts.protocol import SynthRequest, SynthResponse
from app.tts.registry import get_engine


def config_from_env(env: Mapping[str, str] = os.environ) -> HandlerConfig:
    defaults = HandlerConfig()
    return HandlerConfig(
        min_ms_per_char=float(env.get("TTS_MIN_MS_PER_CHAR", defaults.min_ms_per_char)),
        max_ms_per_char=float(env.get("TTS_MAX_MS_PER_CHAR", defaults.max_ms_per_char)),
    )


@cache
def get_handler() -> SynthHandler:
    """The process-wide handler; the engine is created and loaded on first use only."""
    for module in filter(None, os.environ.get("TTS_ENGINE_MODULES", "").split(",")):
        importlib.import_module(module.strip())
    engine = get_engine(os.environ.get("TTS_ENGINE", "fake"))
    engine.load(os.environ.get("TTS_DEVICE", "cpu"))
    return SynthHandler(engine, config=config_from_env())


def handle(request: SynthRequest, engine: TTSEngine | None = None) -> SynthResponse:
    """Process one batch with ``engine`` (already loaded), or with the process engine."""
    if engine is not None:
        return core.handle(request, engine)
    return get_handler().handle(request)
