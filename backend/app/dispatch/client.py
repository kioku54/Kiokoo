"""Clients that send one ``SynthRequest`` batch to a TTS endpoint (architecture Part II §4).

All clients implement ``EndpointClient`` and fail with one of three exceptions, which tell the
dispatcher what to do next:

* ``EndpointUnavailable``: platform error, 5xx/429, no GPU, connection refused, retryable
  request-level error → retry later with backoff (show "waiting for a render machine");
* ``EndpointTimeout``: no result within ``timeout`` → retry with backoff, maybe smaller batch;
* ``EndpointRejected``: the request itself is wrong (4xx, engine mismatch, bad credentials)
  → resending it unchanged will not help: fail the job.

Per-item failures are not exceptions: they come back as ``ok=false`` results.

Implementations:

* ``InProcessClient``: runs ``SynthHandler`` in a worker thread of this process (tests, dev).
* ``LocalHttpClient``: ``POST {url}/synth`` on ``tts-endpoint/server_local.py``.
* ``ModalClient``: the same HTTP contract on a Modal web endpoint (``tts-endpoint/modal_entry.py``
  serves the same ASGI app), bearer token required; follows Modal's 303 redirects for
  requests longer than its synchronous window.
* ``RunPodClient``: RunPod Serverless queue API — ``POST /runsync`` (or ``/run``), then
  ``GET /status/{id}`` until terminal; ``POST /cancel/{id}`` when our deadline passes.
* ``RoutingClient``: engines listed in ``tts_inprocess_engines`` (hosted APIs such as
  ElevenLabs) -> ``InProcessClient``, the others -> the configured endpoint.
"""

# The contract takes an explicit per-call deadline (``timeout=``); RunPod polling and job
# cancellation need it as a number rather than an enclosing ``asyncio.timeout`` scope.
# ruff: noqa: ASYNC109

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol

import httpx
from pydantic import ValidationError

from app.core.config import Settings
from app.tts.base import EngineRequestError
from app.tts.handler import SynthHandler
from app.tts.protocol import (
    AUTH_FAILED,
    ENGINE_MISMATCH,
    INVALID_REQUEST,
    QUOTA_EXCEEDED,
    REQUEST_ERROR_CODES,
    SynthRequest,
    SynthRequestError,
    SynthResponse,
)
from app.tts.registry import UnknownEngineError, get_engine


class EndpointError(Exception):
    """Base class; also raised for a malformed endpoint response.

    ``code`` is the request-level error code (``app.tts.protocol``) when the endpoint gave one,
    e.g. ``quota_exceeded``; the dispatcher puts it first in the job's error.
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class EndpointUnavailable(EndpointError):
    pass


class EndpointTimeout(EndpointError):
    pass


class EndpointRejected(EndpointError):
    pass


class EndpointClient(Protocol):
    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse: ...

    async def aclose(self) -> None: ...


_CONNECT_TIMEOUT_S = 10.0
_NON_RETRYABLE_CODES = (ENGINE_MISMATCH, INVALID_REQUEST, QUOTA_EXCEEDED, AUTH_FAILED)


def _checked(req: SynthRequest, res: SynthResponse) -> SynthResponse:
    """The response must answer every item, in order."""
    got = [r.segment_key for r in res.results]
    if got != [item.segment_key for item in req.items]:
        raise EndpointError("endpoint response does not match the request items")
    return res


def _parse(req: SynthRequest, payload: Any) -> SynthResponse:
    try:
        res = SynthResponse.model_validate(payload)
    except ValidationError as exc:
        raise EndpointError(f"malformed endpoint response: {exc.error_count()} errors") from exc
    return _checked(req, res)


def _from_request_error(exc: SynthRequestError | EngineRequestError) -> EndpointError:
    cls = EndpointUnavailable if exc.retryable else EndpointRejected
    return cls(str(exc), code=exc.code)


def _error_code(resp: httpx.Response) -> str | None:
    """The request error code of an ``app.tts.server`` error body (``{"error": code}``)."""
    try:
        payload = resp.json()
    except ValueError:
        return None
    code = payload.get("error") if isinstance(payload, dict) else None
    return code if code in REQUEST_ERROR_CODES else None


def _raise_for_status(resp: httpx.Response) -> None:
    if resp.is_success:
        return
    code = resp.status_code
    msg = f"endpoint returned HTTP {code}: {resp.text[:300]}"
    if code in (408, 504, 524):
        raise EndpointTimeout(msg)
    if code >= 500 or code == 429:
        raise EndpointUnavailable(msg, code=_error_code(resp))
    raise EndpointRejected(msg, code=_error_code(resp))


async def _send(
    http: httpx.AsyncClient, method: str, url: str, timeout: float, **kwargs: Any
) -> httpx.Response:
    """One HTTP call bounded by ``timeout`` overall, with errors mapped to Endpoint*."""
    if timeout <= 0:
        raise EndpointTimeout("deadline exceeded")
    try:
        async with asyncio.timeout(timeout):
            resp = await http.request(
                method,
                url,
                timeout=httpx.Timeout(timeout, connect=min(_CONNECT_TIMEOUT_S, timeout)),
                **kwargs,
            )
    except TimeoutError as exc:
        raise EndpointTimeout(f"no response within {timeout:.1f}s") from exc
    except httpx.ConnectTimeout as exc:
        raise EndpointUnavailable(f"cannot connect to endpoint: {type(exc).__name__}") from exc
    except httpx.TimeoutException as exc:
        raise EndpointTimeout(f"endpoint timed out: {type(exc).__name__}") from exc
    except httpx.TransportError as exc:
        raise EndpointUnavailable(f"cannot reach endpoint: {type(exc).__name__}") from exc
    _raise_for_status(resp)
    return resp


def _json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError as exc:
        raise EndpointError("endpoint response is not JSON") from exc


# --- in-process ---------------------------------------------------------------------------


class InProcessClient:
    """Runs the endpoint handler in this process (blocking work in a worker thread).

    With no ``handler``, one is created per requested engine from the registry and loaded on
    ``device``. A timed-out call cannot interrupt the worker thread; it finishes in background.
    """

    def __init__(self, handler: SynthHandler | None = None, *, device: str = "cpu") -> None:
        self._fixed = handler
        self._device = device
        self._handlers: dict[str, SynthHandler] = {}

    def _handler_for(self, engine_name: str) -> SynthHandler:
        if self._fixed is not None:
            return self._fixed
        handler = self._handlers.get(engine_name)
        if handler is None:
            try:
                engine = get_engine(engine_name)
                engine.load(self._device)
            except UnknownEngineError as exc:
                raise EndpointRejected(
                    f"unknown engine {engine_name!r}", code=INVALID_REQUEST
                ) from exc
            except EngineRequestError as exc:  # e.g. no API key configured
                raise _from_request_error(exc) from exc
            handler = self._handlers[engine_name] = SynthHandler(engine)
        return handler

    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse:
        handler = self._handler_for(req.engine)
        try:
            res = await asyncio.wait_for(asyncio.to_thread(handler.handle, req), timeout)
        except TimeoutError as exc:
            raise EndpointTimeout(f"no result within {timeout:.1f}s") from exc
        except SynthRequestError as exc:
            raise _from_request_error(exc) from exc
        except Exception as exc:
            raise EndpointUnavailable(f"handler crashed: {exc!r}") from exc
        return _checked(req, res)

    async def aclose(self) -> None:
        handlers = [self._fixed] if self._fixed else list(self._handlers.values())
        for handler in handlers:
            handler.close()
            close_engine = getattr(handler.engine, "close", None)
            if callable(close_engine):
                close_engine()
        self._handlers.clear()


# --- plain HTTP: local server and Modal ---------------------------------------------------


class _HttpSynthClient:
    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            transport=transport,
            follow_redirects=True,
        )

    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse:
        # 409 (non-retryable request error) and 503 (retryable one) from app.tts.server map
        # to Rejected / Unavailable through the status code.
        resp = await _send(self._http, "POST", "/synth", timeout, json=req.model_dump(mode="json"))
        return _parse(req, _json(resp))

    async def aclose(self) -> None:
        await self._http.aclose()


class LocalHttpClient(_HttpSynthClient):
    """``tts-endpoint/server_local.py`` (fake engine) on a dev machine or in Compose."""


class ModalClient(_HttpSynthClient):
    """A Modal web endpoint serving ``app.tts.server.create_app`` (``modal_entry.py``).

    ``base_url`` is the endpoint URL Modal prints on deploy; ``api_key`` is the bearer token
    the app checks (``TTS_ENDPOINT_TOKEN`` on the Modal side).
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("ModalClient needs an api_key")
        super().__init__(base_url, api_key=api_key, transport=transport)


# --- RunPod Serverless --------------------------------------------------------------------

_RUNPOD_PENDING = {"IN_QUEUE", "IN_PROGRESS"}


class RunPodClient:
    """RunPod Serverless queue endpoint; ``base_url`` is ``https://api.runpod.ai/v2/<id>``.

    The request goes out as ``{"input": SynthRequest, "policy": {"executionTimeout": ms}}`` so
    the platform also kills a runaway job. ``/runsync`` returns the result directly when the
    job finishes within RunPod's synchronous window, otherwise its job id, which is polled.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_interval_s: float = 2.0,
        use_runsync: bool = True,
    ) -> None:
        if not api_key:
            raise ValueError("RunPodClient needs an api_key")
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            transport=transport,
        )
        self._poll_interval_s = poll_interval_s
        self._use_runsync = use_runsync

    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        body = {
            "input": req.model_dump(mode="json"),
            "policy": {"executionTimeout": max(1, int(timeout * 1000))},
        }
        path = "/runsync" if self._use_runsync else "/run"
        job = await self._call("POST", path, deadline - loop.time(), json=body)
        job_id = job.get("id")
        try:
            while True:
                status = job.get("status")
                if status == "COMPLETED":
                    return _parse(req, job.get("output"))
                if status not in _RUNPOD_PENDING:
                    raise _runpod_failure(job)
                if not isinstance(job_id, str) or not job_id:
                    raise EndpointError("RunPod response has no job id")
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise EndpointTimeout(f"RunPod job {job_id} still {status} after {timeout}s")
                await asyncio.sleep(min(self._poll_interval_s, remaining))
                job = await self._call("GET", f"/status/{job_id}", deadline - loop.time())
        except EndpointTimeout:
            if isinstance(job_id, str) and job_id:
                await self._cancel(job_id)
            raise

    async def _call(
        self, method: str, path: str, timeout: float, **kwargs: Any
    ) -> Mapping[str, Any]:
        resp = await _send(self._http, method, path, timeout, **kwargs)
        data = _json(resp)
        if not isinstance(data, dict):
            raise EndpointError("RunPod response is not a JSON object")
        return data

    async def _cancel(self, job_id: str) -> None:
        # Best effort: stop paying for a job nobody waits for any more.
        with contextlib.suppress(EndpointError):
            await _send(self._http, "POST", f"/cancel/{job_id}", _CONNECT_TIMEOUT_S)

    async def aclose(self) -> None:
        await self._http.aclose()


def _runpod_failure(job: Mapping[str, Any]) -> EndpointError:
    status = job.get("status")
    error = str(job.get("error") or "")
    msg = f"RunPod job {job.get('id')} {status}: {error[:300]}"
    if status == "TIMED_OUT":
        return EndpointTimeout(msg)
    if status == "FAILED" and error.startswith(_NON_RETRYABLE_CODES):
        return EndpointRejected(msg)
    return EndpointUnavailable(msg)


# --- routing ------------------------------------------------------------------------------


class RoutingClient:
    """Hosted-API engines (``settings.tts_inprocess_engines``, e.g. ElevenLabs) run in this
    process; every other engine goes to the configured GPU endpoint.

    The endpoint client is created on first use: a dispatcher that only renders ElevenLabs
    voices needs no RunPod/Modal URL or key. If it is not configured, requests for GPU engines
    are rejected (the job fails with the reason) instead of crashing the dispatcher.
    """

    def __init__(
        self,
        engines: Iterable[str],
        inprocess: EndpointClient,
        make_remote: Callable[[], EndpointClient],
    ) -> None:
        self.engines = frozenset(engines)
        self.inprocess = inprocess
        self._make_remote = make_remote
        self._remote: EndpointClient | None = None

    @property
    def remote(self) -> EndpointClient:
        if self._remote is None:
            try:
                self._remote = self._make_remote()
            except ValueError as exc:
                raise EndpointRejected(f"TTS endpoint is not configured: {exc}") from exc
        return self._remote

    def client_for(self, engine: str) -> EndpointClient:
        return self.inprocess if engine in self.engines else self.remote

    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse:
        return await self.client_for(req.engine).run(req, timeout=timeout)

    async def aclose(self) -> None:
        await self.inprocess.aclose()
        if self._remote is not None:
            await self._remote.aclose()


# --- factory ------------------------------------------------------------------------------


def make_endpoint_client(settings: Settings) -> EndpointClient:
    """``tts_endpoint_kind``'s client, behind a ``RoutingClient`` when some engines run in
    process (``tts_inprocess_engines``) and the kind is not ``inprocess`` already."""
    if settings.tts_inprocess_engines and settings.tts_endpoint_kind != "inprocess":
        return RoutingClient(
            settings.tts_inprocess_engines, InProcessClient(), lambda: _endpoint_client(settings)
        )
    return _endpoint_client(settings)


def _endpoint_client(settings: Settings) -> EndpointClient:
    kind = settings.tts_endpoint_kind
    url = settings.tts_endpoint_url
    key = settings.tts_endpoint_api_key.get_secret_value() if settings.tts_endpoint_api_key else ""
    match kind:
        case "inprocess":
            return InProcessClient()
        case "local":
            return LocalHttpClient(url, api_key=key or None)
        case "modal":
            return ModalClient(url, api_key=key)
        case "runpod":
            return RunPodClient(url, api_key=key)
