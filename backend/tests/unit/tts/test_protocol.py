from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.tts.protocol import ItemResult, SynthRequest, SynthResponse, leading_error_code

REQUEST_JSON = {
    "engine": "fake",
    "engine_version": "1",
    "voice": {
        "voice_key": "vk",
        "params": {"seed": 7, "temperature": 0.6},
        "ref_audio_url": None,
        "ref_transcript": None,
    },
    "items": [{"segment_key": "sk1", "text": "Xin chào.", "put_url": "https://m/x?sig=1"}],
}


def test_request_round_trip() -> None:
    req = SynthRequest.model_validate(REQUEST_JSON)
    assert req.voice.params["seed"] == 7
    assert req.model_dump(mode="json") == REQUEST_JSON
    assert SynthRequest.model_validate_json(req.model_dump_json()) == req


def test_response_round_trip() -> None:
    res = SynthResponse(
        results=[
            ItemResult(segment_key="a", ok=True, duration_ms=4210),
            ItemResult(segment_key="b", ok=False, error="anomalous_duration", duration_ms=9000),
            ItemResult(segment_key="c", ok=False, error="synthesis_failed: x"),
        ],
        chars=58,
        gpu_seconds=1.5,
    )
    dumped = res.model_dump(mode="json")
    assert dumped["results"][0] == {
        "segment_key": "a",
        "ok": True,
        "duration_ms": 4210,
        "error": None,
    }
    assert dumped["results"][2]["duration_ms"] is None
    assert SynthResponse.model_validate(dumped) == res


def test_unknown_fields_are_ignored() -> None:
    req = SynthRequest.model_validate({**REQUEST_JSON, "future_field": 1})
    assert not hasattr(req, "future_field")


@pytest.mark.parametrize(
    "patch",
    [
        {"items": []},
        {"items": [{"segment_key": "s", "text": "", "put_url": "u"}]},
        {"voice": {"voice_key": ""}},
    ],
)
def test_rejects_invalid_requests(patch: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SynthRequest.model_validate({**REQUEST_JSON, **patch})


@pytest.mark.parametrize(
    "text,code",
    [
        (
            "PermanentJobError: quota_exceeded: TTS endpoint rejected the request: ...",
            "quota_exceeded",
        ),
        ("auth_failed: ElevenLabs refused the API key", "auth_failed"),
        (
            "EndpointUnavailable: engine_unavailable: TTS endpoint unavailable for 600s",
            "engine_unavailable",
        ),
        ("PermanentJobError: TTS endpoint rejected the request: HTTP 400", None),
        ("RuntimeError: boom", None),
        ("not_a_code: x", None),
        (None, None),
    ],
)
def test_leading_error_code(text: str | None, code: str | None) -> None:
    assert leading_error_code(text) == code
