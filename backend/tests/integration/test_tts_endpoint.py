"""Contract test shared by the endpoint clients that run the real handler, against MinIO.

The handler PUTs to real presigned URLs (``Storage.presign_put``) exactly as the dispatcher
will issue them; the WAVs are then read back through the internal client.
"""

from __future__ import annotations

import io
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import soundfile as sf

from app.core.storage import Storage
from app.dispatch.client import EndpointClient, EndpointRejected, InProcessClient, LocalHttpClient
from app.tts.base import VoiceState
from app.tts.fake import FakeEngine
from app.tts.handler import WAV_CONTENT_TYPE, SynthHandler, encode_wav
from app.tts.keys import segment_key, voice_key
from app.tts.protocol import SynthRequest
from app.tts.server import create_app

pytestmark = pytest.mark.integration

TEXTS = [
    "Chương một. Ngày xửa ngày xưa, có một cô bé.",
    "Cô sống cùng bà ở một ngôi làng nhỏ ven sông.",
    "Mỗi sáng, cô dậy thật sớm để đi chợ.",
]


@pytest.fixture(params=["inprocess", "local_http"])
async def client(request: pytest.FixtureRequest) -> AsyncIterator[EndpointClient]:
    handler = SynthHandler(FakeEngine())
    if request.param == "inprocess":
        c: EndpointClient = InProcessClient(handler)
    else:
        app = create_app(handler, auth_token="secret")
        c = LocalHttpClient(
            "http://tts-endpoint", api_key="secret", transport=httpx.ASGITransport(app=app)
        )
    yield c
    await c.aclose()
    handler.close()


def build_request(
    storage: Storage, texts: list[str], *, ref_audio_url: str | None = None, **params: Any
) -> tuple[SynthRequest, list[str]]:
    vk = voice_key(uuid.uuid4(), "fake", "1", params)
    keys = [segment_key(vk, t) for t in texts]
    req = SynthRequest.model_validate(
        {
            "engine": "fake",
            "engine_version": "1",
            "voice": {"voice_key": vk, "params": params, "ref_audio_url": ref_audio_url},
            "items": [
                {
                    "segment_key": key,
                    "text": text,
                    "put_url": storage.presign_put(
                        f"cache/segments/{key}.wav", expires=600, content_type=WAV_CONTENT_TYPE
                    ),
                }
                for key, text in zip(keys, texts, strict=True)
            ],
        }
    )
    return req, [f"cache/segments/{key}.wav" for key in keys]


async def test_batch_lands_in_minio_as_wav(client: EndpointClient, minio_storage: Storage) -> None:
    req, object_keys = build_request(minio_storage, TEXTS, seed=11)

    res = await client.run(req, timeout=60)

    assert [r.segment_key for r in res.results] == [i.segment_key for i in req.items]
    assert all(r.ok for r in res.results)
    assert res.chars == sum(len(t) for t in TEXTS)
    for key, result in zip(object_keys, res.results, strict=True):
        head = minio_storage.head(key)
        assert head is not None
        assert head["ContentType"] == WAV_CONTENT_TYPE
        data, sr = sf.read(io.BytesIO(minio_storage.get_bytes(key)), dtype="float32")
        assert sr == 24_000 and data.ndim == 1
        assert result.duration_ms == round(len(data) * 1000 / sr)


async def test_rerun_same_batch_is_idempotent(
    client: EndpointClient, minio_storage: Storage
) -> None:
    req, object_keys = build_request(minio_storage, TEXTS, seed=3)

    first = await client.run(req, timeout=60)
    before = [minio_storage.get_bytes(k) for k in object_keys]
    second = await client.run(req, timeout=60)
    after = [minio_storage.get_bytes(k) for k in object_keys]

    assert first == second.model_copy(update={"gpu_seconds": first.gpu_seconds})
    assert before == after


async def test_failed_item_does_not_fail_batch(
    client: EndpointClient, minio_storage: Storage
) -> None:
    texts = [TEXTS[0], "Câu này có BOOM nên hỏng.", TEXTS[2]]
    req, object_keys = build_request(minio_storage, texts, fail_if_contains="BOOM")

    res = await client.run(req, timeout=60)

    assert [r.ok for r in res.results] == [True, False, True]
    assert [minio_storage.exists(k) for k in object_keys] == [True, False, True]


async def test_reference_audio_via_presigned_get(
    client: EndpointClient, minio_storage: Storage
) -> None:
    ref_key = f"voices/{uuid.uuid4()}/ref.wav"
    ref = FakeEngine().synthesize(["giọng mẫu"], VoiceState("ref"))[0]
    minio_storage.put_bytes(ref_key, encode_wav(ref, 24_000), content_type=WAV_CONTENT_TYPE)
    req, object_keys = build_request(
        minio_storage, TEXTS[:1], ref_audio_url=minio_storage.presign_get(ref_key, expires=600)
    )

    res = await client.run(req, timeout=60)

    assert res.results[0].ok
    assert minio_storage.exists(object_keys[0])


async def test_engine_mismatch_rejected(client: EndpointClient, minio_storage: Storage) -> None:
    req, object_keys = build_request(minio_storage, TEXTS[:1])
    with pytest.raises(EndpointRejected):
        await client.run(req.model_copy(update={"engine_version": "999"}), timeout=60)
    assert not minio_storage.exists(object_keys[0])
