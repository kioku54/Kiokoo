from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.dispatch.client import (
    EndpointError,
    EndpointRejected,
    EndpointTimeout,
    EndpointUnavailable,
    InProcessClient,
    LocalHttpClient,
    ModalClient,
    RunPodClient,
    make_endpoint_client,
)
from app.tts.base import Audio, VoiceState
from app.tts.fake import FakeEngine
from app.tts.handler import SynthHandler
from app.tts.protocol import ItemResult, SynthRequest, SynthResponse

REQ = SynthRequest.model_validate(
    {
        "engine": "fake",
        "engine_version": "1",
        "voice": {"voice_key": "vk", "params": {"seed": 1}},
        "items": [
            {"segment_key": "s1", "text": "Một.", "put_url": "https://m/s1.wav"},
            {"segment_key": "s2", "text": "Hai.", "put_url": "https://m/s2.wav"},
        ],
    }
)
RES = SynthResponse(
    results=[
        ItemResult(segment_key="s1", ok=True, duration_ms=300),
        ItemResult(segment_key="s2", ok=False, error="anomalous_duration", duration_ms=9000),
    ],
    chars=4,
    gpu_seconds=0.5,
)
RES_JSON = RES.model_dump(mode="json")

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


def transport(handler: Handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)  # type: ignore[arg-type]


def http_client(kind: str, handler: Handler) -> LocalHttpClient | ModalClient:
    if kind == "modal":
        return ModalClient("https://x.modal.run/", api_key="tok", transport=transport(handler))
    return LocalHttpClient("http://tts:8100", transport=transport(handler))


# --- LocalHttp / Modal ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["local", "modal"])
async def test_http_success(kind: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=RES_JSON)

    client = http_client(kind, handler)
    assert await client.run(REQ, timeout=5) == RES
    await client.aclose()

    (request,) = seen
    assert (request.method, request.url.path) == ("POST", "/synth")
    assert json.loads(request.content) == REQ.model_dump(mode="json")
    auth = request.headers.get("authorization")
    assert auth == ("Bearer tok" if kind == "modal" else None)


@pytest.mark.parametrize(
    "status,exc",
    [
        (500, EndpointUnavailable),
        (503, EndpointUnavailable),
        (429, EndpointUnavailable),
        (504, EndpointTimeout),
        (401, EndpointRejected),
        (409, EndpointRejected),
        (422, EndpointRejected),
    ],
)
@pytest.mark.parametrize("kind", ["local", "modal"])
async def test_http_status_mapping(kind: str, status: int, exc: type[Exception]) -> None:
    client = http_client(kind, lambda _: httpx.Response(status, json={"error": "x"}))
    with pytest.raises(exc):
        await client.run(REQ, timeout=5)


@pytest.mark.parametrize(
    "error,exc",
    [
        (httpx.ReadTimeout("slow"), EndpointTimeout),
        (httpx.ConnectTimeout("no route"), EndpointUnavailable),
        (httpx.ConnectError("refused"), EndpointUnavailable),
    ],
)
async def test_http_transport_errors(error: Exception, exc: type[Exception]) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(exc):
        await http_client("local", handler).run(REQ, timeout=5)


async def test_http_overall_timeout() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json=RES_JSON)

    with pytest.raises(EndpointTimeout):
        await http_client("local", handler).run(REQ, timeout=0.05)


async def test_modal_follows_303_to_result() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/synth":
            return httpx.Response(303, headers={"Location": "/__result/abc"})
        assert request.method == "GET"
        return httpx.Response(200, json=RES_JSON)

    assert await http_client("modal", handler).run(REQ, timeout=5) == RES


@pytest.mark.parametrize(
    "body",
    [
        {"results": [], "chars": 0, "gpu_seconds": 0},  # items missing
        {"results": "nope"},
    ],
)
async def test_http_bad_response(body: dict[str, Any]) -> None:
    with pytest.raises(EndpointError):
        await http_client("local", lambda _: httpx.Response(200, json=body)).run(REQ, timeout=5)


def test_modal_requires_key() -> None:
    with pytest.raises(ValueError):
        ModalClient("https://x.modal.run", api_key="")


# --- RunPod ---------------------------------------------------------------------------------


class RunPodFake:
    def __init__(self, first: dict[str, Any], statuses: list[dict[str, Any]] | None = None):
        self.first = first
        self.statuses = statuses or []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith(("/runsync", "/run")):
            return httpx.Response(200, json=self.first)
        if "/status/" in path:
            body = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            return httpx.Response(200, json=body)
        if "/cancel/" in path:
            return httpx.Response(200, json={"id": "j1", "status": "CANCELLED"})
        return httpx.Response(404)

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests]


def runpod(fake: RunPodFake, **kwargs: Any) -> RunPodClient:
    return RunPodClient(
        "https://api.runpod.ai/v2/ep123",
        api_key="rp-key",
        transport=transport(fake),
        poll_interval_s=0,
        **kwargs,
    )


async def test_runpod_runsync_completed() -> None:
    fake = RunPodFake({"id": "j1", "status": "COMPLETED", "output": RES_JSON})
    assert await runpod(fake).run(REQ, timeout=600) == RES

    (request,) = fake.requests
    assert request.url.path == "/v2/ep123/runsync"
    assert request.headers["authorization"] == "Bearer rp-key"
    body = json.loads(request.content)
    assert body["input"] == REQ.model_dump(mode="json")
    assert body["policy"] == {"executionTimeout": 600_000}


async def test_runpod_runsync_pending_then_polls() -> None:
    fake = RunPodFake(
        {"id": "j1", "status": "IN_QUEUE"},
        [
            {"id": "j1", "status": "IN_PROGRESS"},
            {"id": "j1", "status": "COMPLETED", "output": RES_JSON},
        ],
    )
    assert await runpod(fake).run(REQ, timeout=60) == RES
    assert fake.paths() == [
        "POST /v2/ep123/runsync",
        "GET /v2/ep123/status/j1",
        "GET /v2/ep123/status/j1",
    ]


async def test_runpod_async_run_mode() -> None:
    fake = RunPodFake(
        {"id": "j9", "status": "IN_QUEUE"},
        [{"id": "j9", "status": "COMPLETED", "output": RES_JSON}],
    )
    assert await runpod(fake, use_runsync=False).run(REQ, timeout=60) == RES
    assert fake.paths() == ["POST /v2/ep123/run", "GET /v2/ep123/status/j9"]


@pytest.mark.parametrize(
    "job,exc",
    [
        ({"status": "FAILED", "error": "voice_unavailable: download failed"}, EndpointUnavailable),
        ({"status": "FAILED", "error": "CUDA out of memory"}, EndpointUnavailable),
        ({"status": "FAILED", "error": "engine_mismatch: wants fake@2"}, EndpointRejected),
        ({"status": "FAILED", "error": "invalid_request: 3 validation errors"}, EndpointRejected),
        ({"status": "TIMED_OUT"}, EndpointTimeout),
        ({"status": "CANCELLED"}, EndpointUnavailable),
        ({"status": "COMPLETED", "output": {"oops": 1}}, EndpointError),
    ],
)
async def test_runpod_terminal_failures(job: dict[str, Any], exc: type[Exception]) -> None:
    fake = RunPodFake({"id": "j1", "status": "IN_QUEUE"}, [{"id": "j1", **job}])
    with pytest.raises(exc):
        await runpod(fake).run(REQ, timeout=60)


@pytest.mark.parametrize("status,exc", [(500, EndpointUnavailable), (401, EndpointRejected)])
async def test_runpod_http_errors(status: int, exc: type[Exception]) -> None:
    fake = transport(lambda _: httpx.Response(status, text="boom"))
    client = RunPodClient("https://api.runpod.ai/v2/ep", api_key="k", transport=fake)
    with pytest.raises(exc):
        await client.run(REQ, timeout=60)


async def test_runpod_read_timeout() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    client = RunPodClient("https://api.runpod.ai/v2/ep", api_key="k", transport=transport(handler))
    with pytest.raises(EndpointTimeout):
        await client.run(REQ, timeout=60)


async def test_runpod_deadline_cancels_job() -> None:
    fake = RunPodFake({"id": "j1", "status": "IN_QUEUE"}, [{"id": "j1", "status": "IN_QUEUE"}])
    client = RunPodClient(
        "https://api.runpod.ai/v2/ep123",
        api_key="k",
        transport=transport(fake),
        poll_interval_s=0.01,
    )
    with pytest.raises(EndpointTimeout):
        await client.run(REQ, timeout=0.1)
    assert fake.paths()[-1] == "POST /v2/ep123/cancel/j1"


def test_runpod_requires_key() -> None:
    with pytest.raises(ValueError):
        RunPodClient("https://api.runpod.ai/v2/ep", api_key="")


# --- in-process -----------------------------------------------------------------------------


def _no_network(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200)


async def test_inprocess_runs_registry_engine() -> None:
    handler = SynthHandler(FakeEngine(), http=httpx.Client(transport=transport(_no_network)))
    res = await InProcessClient(handler).run(REQ, timeout=5)
    assert [r.ok for r in res.results] == [True, True]


async def test_inprocess_maps_request_errors() -> None:
    client = InProcessClient()
    with pytest.raises(EndpointRejected):
        await client.run(REQ.model_copy(update={"engine": "nope"}), timeout=5)
    with pytest.raises(EndpointRejected):
        await client.run(REQ.model_copy(update={"engine_version": "2"}), timeout=5)

    handler = SynthHandler(
        FakeEngine(),
        http=httpx.Client(transport=transport(lambda _: httpx.Response(404))),
    )
    voice = REQ.voice.model_copy(update={"ref_audio_url": "https://m/ref.wav"})
    with pytest.raises(EndpointUnavailable):
        await InProcessClient(handler).run(REQ.model_copy(update={"voice": voice}), timeout=5)
    await client.aclose()


class SlowEngine(FakeEngine):
    def synthesize(self, texts: list[str], voice: VoiceState) -> list[Audio]:
        time.sleep(0.3)
        return super().synthesize(texts, voice)


async def test_inprocess_timeout() -> None:
    handler = SynthHandler(SlowEngine(), http=httpx.Client(transport=transport(_no_network)))
    with pytest.raises(EndpointTimeout):
        await InProcessClient(handler).run(REQ, timeout=0.05)


# --- factory --------------------------------------------------------------------------------


def _settings(**kw: Any) -> Settings:
    return Settings(**{"_secrets_dir": None, **kw})


@pytest.mark.parametrize(
    "kind,cls",
    [
        ("local", LocalHttpClient),
        ("modal", ModalClient),
        ("runpod", RunPodClient),
        ("inprocess", InProcessClient),
    ],
)
def test_make_endpoint_client(kind: str, cls: type) -> None:
    settings = _settings(tts_endpoint_kind=kind, tts_endpoint_api_key=SecretStr("k"))
    assert isinstance(make_endpoint_client(settings), cls)


def test_settings_defaults_and_platform_key_required() -> None:
    s = _settings()
    assert (s.tts_endpoint_kind, s.tts_request_timeout_s) == ("local", 600.0)
    assert s.tts_endpoint_api_key is None
    with pytest.raises(ValueError):
        make_endpoint_client(_settings(tts_endpoint_kind="runpod"))
