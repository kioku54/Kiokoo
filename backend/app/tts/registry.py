"""Engines by name.

Engines register a zero-argument factory; heavy imports (torch, model code) belong inside the
factory so that importing the registry stays cheap. Creating an engine does not load it:
call ``engine.load(device)`` once per process.
"""

from __future__ import annotations

from collections.abc import Callable

from app.tts.base import TTSEngine
from app.tts.fake import FakeEngine

EngineFactory = Callable[[], TTSEngine]

_factories: dict[str, EngineFactory] = {}


class UnknownEngineError(KeyError):
    pass


def register_engine(name: str, factory: EngineFactory, *, replace: bool = False) -> None:
    if name in _factories and not replace:
        raise ValueError(f"engine {name!r} is already registered")
    _factories[name] = factory


def get_engine(name: str) -> TTSEngine:
    """A new, not yet loaded instance of the engine registered as ``name``."""
    try:
        factory = _factories[name]
    except KeyError:
        raise UnknownEngineError(name) from None
    return factory()


def engine_names() -> list[str]:
    return sorted(_factories)


register_engine(FakeEngine.name, FakeEngine)
