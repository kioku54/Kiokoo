"""``/voices``: presets, preview jobs and URLs; the ``seed-voices`` CLI."""

import uuid

import httpx
import pytest

from app.cli import seed_voices
from app.core.config import Settings
from app.core.storage import Storage
from app.jobs import priority
from app.models import JobKind, Voice
from app.voices.service import DEFAULT_PRESET_NAME, ELEVENLABS_PRESET_NAME, current_preview_key

from .conftest import assert_error
from .helpers import SM, jobs

pytestmark = pytest.mark.integration


async def test_create_and_list(client: httpx.AsyncClient):
    resp = await client.post(
        "/voices", json={"kind": "preset", "name": "Bắc", "engine": "fake", "params": {"seed": 2}}
    )
    assert resp.status_code == 201, resp.text
    voice = resp.json()
    assert voice["kind"] == "preset" and voice["params"] == {"seed": 2}

    listed = (await client.get("/voices")).json()
    assert [v["id"] for v in listed] == [voice["id"]]

    unknown = await client.post("/voices", json={"name": "x", "engine": "nope"})
    assert_error(unknown, 422, "unknown_engine")
    cloned = await client.post("/voices", json={"kind": "cloned", "name": "x", "engine": "fake"})
    assert_error(cloned, 501, "not_implemented")


async def test_preview(
    client: httpx.AsyncClient, db_sessionmaker: SM, minio_storage: Storage, settings: Settings
):
    voice_id = (await client.post("/voices", json={"name": "Nam", "engine": "fake"})).json()["id"]
    url = f"/voices/{voice_id}/preview"

    assert_error(await client.get(url), 404, "not_found")
    resp = await client.post(url)
    assert resp.status_code == 202, resp.text
    assert resp.json() == {"queued": True}
    assert (await client.post(url)).json() == {"queued": False}  # already queued
    [job] = await jobs(db_sessionmaker, JobKind.VOICE_PREVIEW)
    assert job.payload == {"voice_id": voice_id} and job.priority == priority.VOICE_PREVIEW

    async with db_sessionmaker() as s:
        voice = await s.get(Voice, uuid.UUID(voice_id))
        assert voice is not None
    key = current_preview_key(settings, voice)
    assert key.startswith(f"voices/{voice_id}/preview-") and key.endswith(".wav")
    minio_storage.put_bytes(key, b"RIFF-wav", "audio/wav")
    resp = await client.get(url)
    assert resp.status_code == 200, resp.text
    async with httpx.AsyncClient() as http:
        assert (await http.get(resp.json()["url"])).content == b"RIFF-wav"

    assert_error(await client.post(f"/voices/{uuid.uuid4()}/preview"), 404, "voice_not_found")


async def test_seed_voices(db_sessionmaker: SM, client: httpx.AsyncClient):
    # No ElevenLabs key in the test run (tests/conftest.py): the fake-engine preset.
    assert await seed_voices(db_sessionmaker) is True
    assert await seed_voices(db_sessionmaker) is False
    voices = (await client.get("/voices")).json()
    assert [(v["name"], v["engine"]) for v in voices] == [(DEFAULT_PRESET_NAME, "fake")]


async def test_seed_voices_with_elevenlabs_key(db_sessionmaker: SM, client: httpx.AsyncClient):
    settings = Settings(_env_file=None, elevenlabs_api_key="sk_test")  # pyright: ignore[reportCallIssue]
    assert await seed_voices(db_sessionmaker, settings) is True
    assert await seed_voices(db_sessionmaker, settings) is False
    [voice] = (await client.get("/voices")).json()
    assert voice["name"] == ELEVENLABS_PRESET_NAME == "Nhật Phong"
    assert voice["engine"] == "elevenlabs"
    assert voice["params"] == {
        "voice_id": "6adFm46eyy74snVn6YrT",
        "model_id": "eleven_v4",
        "seed": 42,
    }
