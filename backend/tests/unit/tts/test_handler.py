from __future__ import annotations

import io
from collections import defaultdict
from typing import Any

import httpx
import numpy as np
import pytest
import soundfile as sf

from app.tts import handler as handler_module
from app.tts.base import Audio, VoiceState
from app.tts.fake import FakeEngine
from app.tts.handler import HandlerConfig, SynthHandler
from app.tts.protocol import (
    ANOMALOUS_DURATION,
    ENGINE_MISMATCH,
    SYNTHESIS_FAILED,
    TEXT_TOO_LONG,
    UPLOAD_FAILED,
    VOICE_UNAVAILABLE,
    SynthRequest,
    SynthRequestError,
)

S3 = "https://media.test/audiobook"


class FakeS3:
    """Records PUT bodies; ``script[url]`` lists statuses (or exceptions) to return first."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.headers: dict[str, httpx.Headers] = {}
        self.calls: list[tuple[str, str]] = []
        self.script: dict[str, list[int | Exception]] = defaultdict(list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?")[0]
        self.calls.append((request.method, url))
        if self.script[url]:
            step = self.script[url].pop(0)
            if isinstance(step, Exception):
                raise step
            return httpx.Response(step)
        if request.method == "PUT":
            self.objects[url] = request.content
            self.headers[url] = request.headers
            return httpx.Response(200)
        if url in self.objects:
            return httpx.Response(200, content=self.objects[url])
        return httpx.Response(404)


@pytest.fixture
def s3() -> FakeS3:
    return FakeS3()


@pytest.fixture
def sleeps() -> list[float]:
    return []


def make_handler(
    s3: FakeS3, sleeps: list[float], engine: Any = None, **config: Any
) -> SynthHandler:
    return SynthHandler(
        engine or FakeEngine(),
        config=HandlerConfig(**config),
        http=httpx.Client(transport=httpx.MockTransport(s3)),
        sleep=sleeps.append,
    )


def make_request(
    texts: list[str], *, voice_key: str = "vk", ref_audio_url: str | None = None, **params: Any
) -> SynthRequest:
    return SynthRequest.model_validate(
        {
            "engine": "fake",
            "engine_version": "1",
            "voice": {"voice_key": voice_key, "params": params, "ref_audio_url": ref_audio_url},
            "items": [
                {"segment_key": f"seg{i}", "text": t, "put_url": f"{S3}/seg{i}.wav?X-Amz-Sig=s"}
                for i, t in enumerate(texts)
            ],
        }
    )


def url(i: int) -> str:
    return f"{S3}/seg{i}.wav"


TEXTS = ["Xin chào các bạn thân mến.", "Hôm nay trời rất đẹp.", "Chúng ta cùng đọc sách nhé."]


def test_happy_path_uploads_valid_wavs(s3: FakeS3, sleeps: list[float]) -> None:
    res = make_handler(s3, sleeps).handle(make_request(TEXTS, seed=1))

    assert [r.segment_key for r in res.results] == ["seg0", "seg1", "seg2"]
    assert all(r.ok and r.error is None for r in res.results)
    assert res.chars == sum(len(t) for t in TEXTS)
    assert res.gpu_seconds > 0
    for i, text in enumerate(TEXTS):
        data, sr = sf.read(io.BytesIO(s3.objects[url(i)]), dtype="float32")
        info = sf.info(io.BytesIO(s3.objects[url(i)]))
        assert (sr, info.channels, info.subtype) == (24_000, 1, "PCM_16")
        assert res.results[i].duration_ms == round(len(data) * 1000 / sr)
        assert res.results[i].duration_ms == pytest.approx(len(text) / 14 * 1000, abs=1)
        assert s3.headers[url(i)]["content-type"] == "audio/wav"


def test_rerun_is_idempotent(s3: FakeS3, sleeps: list[float]) -> None:
    handler = make_handler(s3, sleeps)
    first = handler.handle(make_request(TEXTS))
    snapshot = dict(s3.objects)
    second = handler.handle(make_request(TEXTS))
    assert s3.objects == snapshot
    assert [r.duration_ms for r in first.results] == [r.duration_ms for r in second.results]


def test_voice_state_cached_per_voice_key_lru(s3: FakeS3, sleeps: list[float]) -> None:
    engine = FakeEngine()
    handler = make_handler(s3, sleeps, engine, voice_cache_size=2)
    for key in ["a", "a", "b", "a", "c"]:  # c evicts b (least recently used)
        handler.handle(make_request(TEXTS[:1], voice_key=key))
    assert engine.prepare_calls == 3
    handler.handle(make_request(TEXTS[:1], voice_key="a"))
    assert engine.prepare_calls == 3
    handler.handle(make_request(TEXTS[:1], voice_key="b"))
    assert engine.prepare_calls == 4


def test_reference_audio_downloaded_once(s3: FakeS3, sleeps: list[float]) -> None:
    ref_url = f"{S3}/voices/v1/ref.wav"
    s3.objects[ref_url] = b"RIFF-reference"
    engine = FakeEngine()
    handler = make_handler(s3, sleeps, engine)

    for _ in range(2):
        handler.handle(make_request(TEXTS[:1], ref_audio_url=ref_url + "?X-Amz-Sig=g"))

    assert s3.calls.count(("GET", ref_url)) == 1
    assert engine.prepare_calls == 1


def test_reference_audio_failure_is_retryable_request_error(
    s3: FakeS3, sleeps: list[float]
) -> None:
    handler = make_handler(s3, sleeps)
    with pytest.raises(SynthRequestError) as info:
        handler.handle(make_request(TEXTS[:1], ref_audio_url=f"{S3}/missing.wav?sig=x"))
    assert info.value.code == VOICE_UNAVAILABLE
    assert info.value.retryable
    assert "sig=" not in str(info.value)
    assert not s3.objects


@pytest.mark.parametrize("engine,version", [("other", "1"), ("fake", "2")])
def test_engine_mismatch(s3: FakeS3, sleeps: list[float], engine: str, version: str) -> None:
    req = make_request(TEXTS).model_copy(update={"engine": engine, "engine_version": version})
    with pytest.raises(SynthRequestError) as info:
        make_handler(s3, sleeps).handle(req)
    assert info.value.code == ENGINE_MISMATCH
    assert not info.value.retryable
    assert not s3.calls


def test_one_failing_item_does_not_fail_the_batch(s3: FakeS3, sleeps: list[float]) -> None:
    texts = [TEXTS[0], "câu này BOOM hỏng rồi", TEXTS[2]]
    res = make_handler(s3, sleeps).handle(make_request(texts, fail_if_contains="BOOM"))

    assert [r.ok for r in res.results] == [True, False, True]
    assert res.results[1].error is not None
    assert res.results[1].error.startswith(SYNTHESIS_FAILED)
    assert res.results[1].duration_ms is None
    assert set(s3.objects) == {url(0), url(2)}
    assert res.chars == len(texts[0]) + len(texts[2])


def test_text_longer_than_max_chars_fails_alone(s3: FakeS3, sleeps: list[float]) -> None:
    res = make_handler(s3, sleeps, FakeEngine(max_chars=30)).handle(
        make_request([TEXTS[0], "x" * 31])
    )
    assert res.results[0].ok
    assert res.results[1].error is not None
    assert res.results[1].error.startswith(TEXT_TOO_LONG)


def test_anomaly_rerendered_with_next_seed(s3: FakeS3, sleeps: list[float]) -> None:
    texts = [TEXTS[0], "GLITCH và một câu bình thường"]
    res = make_handler(s3, sleeps).handle(
        make_request(texts, seed=5, glitch_if_contains="GLITCH", glitch_seeds=[5])
    )

    assert all(r.ok for r in res.results)
    assert res.results[1].duration_ms == pytest.approx(len(texts[1]) / 14 * 1000, abs=1)
    data, _ = sf.read(io.BytesIO(s3.objects[url(1)]), dtype="float32")
    retry_audio = FakeEngine().synthesize([texts[1]], VoiceState("vk", {"seed": 6}))[0]
    np.testing.assert_allclose(data, retry_audio, atol=1 / 2**15)


def test_persistent_anomaly_fails_item(s3: FakeS3, sleeps: list[float]) -> None:
    texts = [TEXTS[0], "GLITCH và một câu bình thường"]
    res = make_handler(s3, sleeps).handle(make_request(texts, glitch_if_contains="GLITCH"))

    assert res.results[0].ok
    bad = res.results[1]
    assert (bad.ok, bad.error) == (False, ANOMALOUS_DURATION)
    assert bad.duration_ms == pytest.approx(5 * len(texts[1]) / 14 * 1000, abs=1)
    assert set(s3.objects) == {url(0)}


def test_short_texts_skip_anomaly_check(s3: FakeS3, sleeps: list[float]) -> None:
    res = make_handler(s3, sleeps).handle(make_request(["GLITCH!"], glitch_if_contains="GLITCH"))
    assert res.results[0].ok


def test_anomaly_bounds_are_configurable(s3: FakeS3, sleeps: list[float]) -> None:
    res = make_handler(s3, sleeps, max_ms_per_char=50).handle(make_request(TEXTS[:1]))
    assert res.results[0].error == ANOMALOUS_DURATION


def test_upload_retries_with_backoff(s3: FakeS3, sleeps: list[float]) -> None:
    s3.script[url(0)] = [503, httpx.ConnectError("reset")]
    res = make_handler(s3, sleeps).handle(make_request(TEXTS[:1]))

    assert res.results[0].ok
    assert s3.calls.count(("PUT", url(0))) == 3
    assert sleeps == [0.5, 1.0]


def test_upload_gives_up_after_three_attempts(s3: FakeS3, sleeps: list[float]) -> None:
    s3.script[url(0)] = [500, 502, 503]
    res = make_handler(s3, sleeps).handle(make_request(TEXTS[:2]))

    assert res.results[0].error == f"{UPLOAD_FAILED}: HTTP 503"
    assert res.results[1].ok
    assert res.chars == len(TEXTS[1])


def test_upload_client_error_not_retried(s3: FakeS3, sleeps: list[float]) -> None:
    s3.script[url(0)] = [403]
    res = make_handler(s3, sleeps).handle(make_request(TEXTS[:1]))

    assert res.results[0].error == f"{UPLOAD_FAILED}: HTTP 403"
    assert s3.calls.count(("PUT", url(0))) == 1
    assert sleeps == []


class BadEngine(FakeEngine):
    """Returns malformed output for texts starting with '!'; drops items when 'DROP' given."""

    def synthesize(self, texts: list[str], voice: VoiceState) -> list[Audio]:
        if any("DROP" in t for t in texts) and len(texts) > 1:
            return super().synthesize(texts[:-1], voice)
        out = super().synthesize(texts, voice)
        empty = np.zeros((0,), np.float32)
        return [empty if t.startswith("!") else a for t, a in zip(texts, out, strict=True)]


def test_malformed_engine_output_is_isolated(s3: FakeS3, sleeps: list[float]) -> None:
    texts = [TEXTS[0], "! câu trả về âm thanh rỗng", "DROP khi chạy theo lô"]
    res = make_handler(s3, sleeps, BadEngine()).handle(make_request(texts))

    assert [r.ok for r in res.results] == [True, False, True]
    assert res.results[1].error is not None
    assert res.results[1].error.startswith(SYNTHESIS_FAILED)


def test_module_handle_reuses_handler_per_engine() -> None:
    engine = FakeEngine()
    s3 = FakeS3()
    handler_module._handlers[engine] = make_handler(s3, [], engine)
    req = make_request(TEXTS[:1])
    handler_module.handle(req, engine)
    handler_module.handle(req, engine)
    assert engine.prepare_calls == 1
    assert len(s3.objects) == 1
