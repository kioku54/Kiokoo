from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

import handler
from app.tts.handler import SynthHandler
from app.tts.registry import get_engine


@pytest.fixture
def uploads(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bytes]]:
    """Make the process handler PUT into a dict instead of the network."""
    store: dict[str, bytes] = {}

    def transport(request: httpx.Request) -> httpx.Response:
        store[str(request.url)] = request.content
        return httpx.Response(200)

    engine = get_engine("fake")
    engine.load("cpu")
    fake = SynthHandler(engine, http=httpx.Client(transport=httpx.MockTransport(transport)))
    monkeypatch.setattr(handler, "get_handler", lambda: fake)
    yield store
    fake.close()
