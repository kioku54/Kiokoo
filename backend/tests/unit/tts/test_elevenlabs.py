"""``ElevenLabsEngine`` against ``httpx.MockTransport``: no real API call here (see tests/live)."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

import httpx
import numpy as np
import pytest
from prometheus_client import REGISTRY
from pydantic import SecretStr

from app.tts import elevenlabs as elevenlabs_module
from app.tts.base import EngineError, EngineRequestError, Voice, VoiceState
from app.tts.elevenlabs import ElevenLabsEngine, pcm16_to_float32
from app.tts.handler import HandlerConfig, SynthHandler
from app.tts.protocol import (
    AUTH_FAILED,
    ENGINE_UNAVAILABLE,
    INVALID_REQUEST,
    QUOTA_EXCEEDED,
    SYNTHESIS_FAILED,
    VOICE_UNAVAILABLE,
    SynthRequest,
    SynthRequestError,
)

KEY = "sk_test_never_logged_0123456789"
PARAMS: dict[str, Any] = {"voice_id": "6adFm46eyy74snVn6YrT", "model_id": "eleven_v4", "seed": 42}
VOICE = VoiceState(voice_key="vk", params=PARAMS)

Handler = Callable[[httpx.Request], httpx.Response]


def credits_billed(model: str) -> float:
    """Total of the kioku_tts_credits counter (provider credits billed) for ``model``."""
    labels = {"engine": "elevenlabs", "model": model}
    return REGISTRY.get_sample_value("kioku_tts_credits_total", labels) or 0.0


def pcm_for(text: str) -> bytes:
    """~66 ms of audio per character, like eleven_v4 on Vietnamese; a non-silent ramp."""
    n = max(1, round(len(text) * 0.066 * 24_000))
    samples = (np.arange(n) % 2000 - 1000).astype("<i2") * 8
    return samples.tobytes()


def ok(request: httpx.Request) -> httpx.Response:
    text = json.loads(request.content)["text"]
    return httpx.Response(200, content=pcm_for(text), headers={"character-cost": str(len(text))})


def error(status: int, detail_status: str | None = None, **headers: str) -> httpx.Response:
    body = {"detail": {"status": detail_status, "message": "nope"}} if detail_status else {}
    return httpx.Response(status, json=body, headers=headers)


class Api:
    """Mock ElevenLabs: ``script[text]`` lists responses to give first for that text; then
    ``ok``. Records every request and the peak number of requests in flight."""

    def __init__(self, delay_s: float = 0.0) -> None:
        self.requests: list[httpx.Request] = []
        self.script: dict[str, list[httpx.Response | Exception]] = {}
        self.delay_s = delay_s
        self.inflight = 0
        self.peak = 0
        self._lock = threading.Lock()

    def texts(self) -> Counter[str]:
        return Counter(json.loads(r.content)["text"] for r in self.requests)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            self.requests.append(request)
            self.inflight += 1
            self.peak = max(self.peak, self.inflight)
        try:
            if self.delay_s:
                time.sleep(self.delay_s)
            text = json.loads(request.content)["text"]
            steps = self.script.get(text)
            if steps:
                step = steps.pop(0)
                if isinstance(step, Exception):
                    raise step
                return step
            return ok(request)
        finally:
            with self._lock:
                self.inflight -= 1


def make_engine(api: Api, *, sleeps: list[float] | None = None, **kw: Any) -> ElevenLabsEngine:
    engine = ElevenLabsEngine(
        SecretStr(KEY),
        base_url="https://el.test",
        transport=httpx.MockTransport(api),
        sleep=(sleeps if sleeps is not None else []).append,
        **kw,
    )
    engine.load("cpu")
    return engine


def make_handler(engine: ElevenLabsEngine, puts: list[str]) -> SynthHandler:
    def s3(request: httpx.Request) -> httpx.Response:
        puts.append(str(request.url))
        return httpx.Response(200)

    return SynthHandler(
        engine,
        config=HandlerConfig(),
        http=httpx.Client(transport=httpx.MockTransport(s3)),
        sleep=lambda _: None,
    )


def make_request(texts: list[str], **params: Any) -> SynthRequest:
    return SynthRequest.model_validate(
        {
            "engine": "elevenlabs",
            "engine_version": "1",
            "voice": {"voice_key": "vk", "params": {**PARAMS, **params}},
            "items": [
                {"segment_key": f"s{i}", "text": t, "put_url": f"https://media.test/s{i}.wav"}
                for i, t in enumerate(texts)
            ],
        }
    )


# --- success ------------------------------------------------------------------------------


def test_request_shape_and_audio() -> None:
    api = Api()
    engine = make_engine(api)
    text = "Xin chào, đây là giọng đọc thử."
    credits_before = credits_billed("eleven_v4")

    (audio,) = engine.synthesize([text], VOICE)

    (req,) = api.requests
    assert req.method == "POST"
    assert req.url.path == "/v1/text-to-speech/6adFm46eyy74snVn6YrT"
    assert req.url.params["output_format"] == "pcm_24000"
    assert req.headers["xi-api-key"] == KEY
    assert json.loads(req.content) == {
        "text": text,
        "model_id": "eleven_v4",
        "language_code": "vi",
        "seed": 42,
        "apply_text_normalization": "off",
    }
    assert audio.dtype == np.float32
    np.testing.assert_array_equal(audio, pcm16_to_float32(pcm_for(text)))
    after = credits_billed("eleven_v4")
    assert after - credits_before == len(text)


def test_voice_settings_and_language_are_passed_through() -> None:
    api = Api()
    engine = make_engine(api)
    voice = VoiceState(
        voice_key="vk",
        params={**PARAMS, "voice_settings": {"stability": 0.5}, "language_code": "en"},
    )
    engine.synthesize(["Hello there."], voice)
    body = json.loads(api.requests[0].content)
    assert body["voice_settings"] == {"stability": 0.5}
    assert body["language_code"] == "en"


def test_pcm16_conversion() -> None:
    pcm = np.array([0, 16384, -32768, 32767], dtype="<i2").tobytes()
    audio = pcm16_to_float32(pcm)
    assert audio.dtype == np.float32
    np.testing.assert_allclose(audio, [0.0, 0.5, -1.0, 32767 / 32768])
    with pytest.raises(EngineError):
        pcm16_to_float32(b"\x00\x01\x02")


def test_results_keep_the_order_of_texts() -> None:
    api = Api(delay_s=0.01)
    engine = make_engine(api)
    texts = [f"Câu số {i} " + "a" * i for i in range(7)]
    out = engine.synthesize(texts, VOICE)
    assert [a.shape[0] for a in out] == [pcm16_to_float32(pcm_for(t)).shape[0] for t in texts]


# --- retries ------------------------------------------------------------------------------


def test_429_honours_retry_after_then_succeeds() -> None:
    api = Api()
    api.script["Một."] = [error(429, "too_many_concurrent_requests", **{"Retry-After": "2"})]
    sleeps: list[float] = []
    engine = make_engine(api, sleeps=sleeps)

    (audio,) = engine.synthesize(["Một."], VOICE)

    assert audio.shape[0] > 0
    assert api.texts()["Một."] == 2
    assert sleeps == [2.0]


def test_retry_wait_is_capped_and_backs_off() -> None:
    api = Api()
    api.script["Một."] = [
        error(429, **{"Retry-After": "3600"}),
        error(503),
        httpx.ConnectError("down"),
    ]
    sleeps: list[float] = []
    engine = make_engine(api, sleeps=sleeps, max_retry_wait_s=10.0, backoff_s=1.0)

    engine.synthesize(["Một."], VOICE)

    assert sleeps == [10.0, 2.0, 4.0]


def test_5xx_exhaustion_is_a_retryable_request_error() -> None:
    api = Api()
    api.script["Một."] = [error(500) for _ in range(10)]
    engine = make_engine(api, max_attempts=3)

    with pytest.raises(EngineRequestError) as exc_info:
        engine.synthesize(["Một.", "Hai."], VOICE)

    assert exc_info.value.code == ENGINE_UNAVAILABLE
    assert exc_info.value.retryable
    assert api.texts()["Một."] == 3


def test_handler_turns_exhaustion_into_retryable_synth_error_without_rebilling() -> None:
    """Provider down for one text: the request is retried later as a whole (not silence), and
    the texts that did succeed are not requested (billed) again on the resend."""
    api = Api()
    api.script["Hai."] = [error(502) for _ in range(3)]
    engine = make_engine(api, max_attempts=3)
    handler = make_handler(engine, puts := [])
    req = make_request(["Một.", "Hai.", "Ba."])

    with pytest.raises(SynthRequestError) as exc_info:
        handler.handle(req)
    assert (exc_info.value.code, exc_info.value.retryable) == (ENGINE_UNAVAILABLE, True)
    assert puts == []

    res = handler.handle(req)  # the dispatcher resends after its backoff

    assert all(r.ok for r in res.results)
    assert api.texts() == Counter({"Một.": 1, "Hai.": 4, "Ba.": 1})


# --- fatal errors -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response,code",
    [
        (error(401, "quota_exceeded"), QUOTA_EXCEEDED),
        (error(402), QUOTA_EXCEEDED),
        (error(429, "quota_exceeded"), QUOTA_EXCEEDED),
        (error(401, "invalid_api_key"), AUTH_FAILED),
        (error(403), AUTH_FAILED),
        (error(404, "voice_not_found"), VOICE_UNAVAILABLE),
    ],
)
def test_fatal_errors_are_not_retried(response: httpx.Response, code: str) -> None:
    api = Api()
    api.script["Một."] = [response]
    sleeps: list[float] = []
    engine = make_engine(api, sleeps=sleeps, max_concurrency=1)

    with pytest.raises(EngineRequestError) as exc_info:
        engine.synthesize(["Một.", "Hai.", "Ba."], VOICE)

    assert (exc_info.value.code, exc_info.value.retryable) == (code, False)
    assert sleeps == []
    # One request at a time: the error stops the batch before the other texts are sent.
    assert len(api.requests) == 1


def test_quota_through_the_handler_is_a_non_retryable_request_error() -> None:
    api = Api()
    for text in ("Một.", "Hai.", "Ba."):
        api.script[text] = [error(401, "quota_exceeded")]
    engine = make_engine(api)
    handler = make_handler(engine, puts := [])

    with pytest.raises(SynthRequestError) as exc_info:
        handler.handle(make_request(["Một.", "Hai.", "Ba."]))

    assert (exc_info.value.code, exc_info.value.retryable) == (QUOTA_EXCEEDED, False)
    assert puts == []
    assert len(api.requests) <= 3  # no item-by-item retry


def test_bad_text_fails_only_its_item_and_the_others_are_billed_once() -> None:
    api = Api()
    api.script["Xấu."] = [error(400, "invalid_text"), error(400, "invalid_text")]
    engine = make_engine(api)
    handler = make_handler(engine, puts := [])

    res = handler.handle(make_request(["Một.", "Xấu.", "Ba."]))

    assert [r.ok for r in res.results] == [True, False, True]
    assert (res.results[1].error or "").startswith(SYNTHESIS_FAILED)
    assert len(puts) == 2
    # The batch raised, the handler retried item by item: the good texts came from the cache.
    assert api.texts() == Counter({"Một.": 1, "Xấu.": 2, "Ba.": 1})


def test_anomaly_rerender_uses_seed_plus_one() -> None:
    long_text = "Một câu khá dài để kiểm tra thời lượng bất thường."
    api = Api()
    api.script[long_text] = [httpx.Response(200, content=b"\x00\x00" * 24_000 * 60)]
    engine = make_engine(api)
    handler = make_handler(engine, puts := [])

    res = handler.handle(make_request([long_text]))

    assert res.results[0].ok and len(puts) == 1
    seeds = [json.loads(r.content)["seed"] for r in api.requests]
    assert seeds == [42, 43]


def test_missing_key_fails_on_load_without_network() -> None:
    api = Api()
    engine = ElevenLabsEngine(SecretStr("  "), transport=httpx.MockTransport(api))
    with pytest.raises(EngineRequestError) as exc_info:
        engine.load("cpu")
    assert (exc_info.value.code, exc_info.value.retryable) == (AUTH_FAILED, False)
    assert api.requests == []
    with pytest.raises(EngineRequestError):
        ElevenLabsEngine(None).load("cpu")


@pytest.mark.parametrize(
    "params", [{"model_id": "m"}, {"voice_id": "v"}, {**PARAMS, "voice_settings": 3}]
)
def test_bad_voice_params_are_invalid_requests(params: dict[str, Any]) -> None:
    engine = make_engine(Api())
    with pytest.raises(EngineRequestError) as exc_info:
        engine.prepare_voice(Voice(voice_key="vk", params=params))
    assert (exc_info.value.code, exc_info.value.retryable) == (INVALID_REQUEST, False)


# --- concurrency and cache ----------------------------------------------------------------


def test_concurrency_is_bounded() -> None:
    api = Api(delay_s=0.03)
    engine = make_engine(api, max_concurrency=3)
    engine.synthesize([f"Câu {i}." for i in range(10)], VOICE)
    assert len(api.requests) == 10
    assert 2 <= api.peak <= 3


def test_concurrency_bound_holds_across_concurrent_calls() -> None:
    api = Api(delay_s=0.03)
    engine = make_engine(api, max_concurrency=2)
    threads = [
        threading.Thread(target=engine.synthesize, args=([f"{n}-{i}." for i in range(4)], VOICE))
        for n in range(3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(api.requests) == 12
    assert api.peak <= 2


def test_cache_is_keyed_by_everything_the_api_sees_and_bounded() -> None:
    api = Api()
    engine = make_engine(api)
    engine.synthesize(["Một."], VOICE)
    engine.synthesize(["Một."], VOICE)
    engine.synthesize(["Một."], VOICE.with_params(seed=43))
    engine.synthesize(["Một."], VOICE.with_params(model_id="eleven_v3"))
    assert len(api.requests) == 3

    # One request at a time, so which text is evicted is deterministic.
    small = make_engine(api := Api(), cache_bytes=len(pcm_for("Một.")) + 10, max_concurrency=1)
    small.synthesize(["Một.", "Hai."], VOICE)  # "Hai." evicts "Một."
    small.synthesize(["Hai.", "Một."], VOICE)  # "Hai." from the cache, "Một." again
    assert api.texts() == Counter({"Một.": 2, "Hai.": 1})
    assert len(small.cache) == 1


# --- secrets ------------------------------------------------------------------------------


class _LogRecorder:
    """Stands in for the module's structlog logger (whose output sink depends on how earlier
    tests configured structlog) and records every event with its fields."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, level: str) -> Callable[..., None]:
        def record(event: str, **fields: Any) -> None:
            self.events.append((event, fields))

        return record


def test_key_never_in_repr_errors_or_logs(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)  # httpx logs every request line at INFO
    recorder = _LogRecorder()
    monkeypatch.setattr(elevenlabs_module, "log", recorder)
    api = Api()
    api.script["Một."] = [error(503), error(401, "quota_exceeded")]
    engine = make_engine(api)
    with pytest.raises(EngineRequestError) as exc_info:
        engine.synthesize(["Một."], VOICE)
    engine.synthesize(["Hai."], VOICE)

    assert KEY not in repr(engine)
    assert "configured" in repr(engine)
    assert KEY not in str(exc_info.value)
    assert [e for e, _ in recorder.events] == ["elevenlabs.retry", "elevenlabs.request"]
    out = capsys.readouterr()
    for text in (repr(recorder.events), caplog.text, out.out, out.err):
        assert KEY not in text
        assert "Một." not in text and "Hai." not in text  # never the book text either
