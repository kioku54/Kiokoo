"""Endpoint client edge cases: malformed bodies, crashing handlers, RunPod protocol errors,
and a best-effort cancel that must not mask the timeout."""

from typing import Any

import httpx
import pytest

from app.dispatch.client import (
    EndpointError,
    EndpointTimeout,
    EndpointUnavailable,
    InProcessClient,
    LocalHttpClient,
    RunPodClient,
)
from app.tts.handler import SynthHandler
from app.tts.protocol import SynthRequest, SynthResponse

from .test_client import REQ, transport


async def test_non_json_body_is_an_endpoint_error() -> None:
    client = LocalHttpClient(
        "http://tts:8100", transport=transport(lambda _: httpx.Response(200, text="<html>"))
    )
    with pytest.raises(EndpointError, match="not JSON"):
        await client.run(REQ, timeout=5)


class CrashingHandler(SynthHandler):
    def __init__(self) -> None:
        pass

    def handle(self, request: SynthRequest) -> SynthResponse:
        raise MemoryError("CUDA out of memory")


async def test_inprocess_handler_crash_is_retryable() -> None:
    with pytest.raises(EndpointUnavailable, match="handler crashed"):
        await InProcessClient(CrashingHandler()).run(REQ, timeout=5)


async def test_inprocess_creates_one_handler_per_engine() -> None:
    client = InProcessClient()
    first = client._handler_for("fake")  # pyright: ignore[reportPrivateUsage]
    assert client._handler_for("fake") is first  # pyright: ignore[reportPrivateUsage]


def runpod(handler: Any, **kwargs: Any) -> RunPodClient:
    return RunPodClient(
        "https://api.runpod.ai/v2/ep",
        api_key="k",
        transport=transport(handler),
        poll_interval_s=0,
        **kwargs,
    )


@pytest.mark.parametrize(
    "body",
    [
        [1, 2],  # not an object
        {"status": "IN_QUEUE"},  # pending without an id: cannot poll
        {"id": "", "status": "IN_PROGRESS"},
    ],
)
async def test_runpod_protocol_errors(body: Any) -> None:
    with pytest.raises(EndpointError):
        await runpod(lambda _: httpx.Response(200, json=body)).run(REQ, timeout=5)


async def test_runpod_failed_cancel_does_not_mask_the_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "/cancel/" in request.url.path:
            return httpx.Response(500, text="cannot cancel")
        return httpx.Response(200, json={"id": "j1", "status": "IN_QUEUE"})

    client = RunPodClient(
        "https://api.runpod.ai/v2/ep",
        api_key="k",
        transport=transport(handler),
        poll_interval_s=0.01,
    )
    with pytest.raises(EndpointTimeout):
        await client.run(REQ, timeout=0.05)


async def test_runpod_timeout_without_job_id_cancels_nothing() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(EndpointTimeout):
        await runpod(handler).run(REQ, timeout=5)
    assert not any("/cancel/" in c for c in calls)
