from __future__ import annotations

import importlib
import importlib.util
from typing import Any

import pytest
from fastapi.testclient import TestClient

import handler
import runpod_entry
from app.tts.fake import FakeEngine
from app.tts.protocol import SynthRequest

REQUEST: dict[str, Any] = {
    "engine": "fake",
    "engine_version": "1",
    "voice": {"voice_key": "vk", "params": {"seed": 2}},
    "items": [
        {"segment_key": "s1", "text": "Xin chào các bạn.", "put_url": "https://m/s1.wav"},
        {"segment_key": "s2", "text": "Tạm biệt nhé.", "put_url": "https://m/s2.wav"},
    ],
}


def test_config_from_env() -> None:
    cfg = handler.config_from_env({"TTS_MIN_MS_PER_CHAR": "40", "TTS_MAX_MS_PER_CHAR": "120"})
    assert (cfg.min_ms_per_char, cfg.max_ms_per_char) == (40.0, 120.0)


def test_get_handler_loads_engine_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_ENGINE", "fake")
    monkeypatch.setenv("TTS_DEVICE", "cpu")
    handler.get_handler.cache_clear()
    first = handler.get_handler()
    try:
        assert first is handler.get_handler()
        assert isinstance(first.engine, FakeEngine)
        assert first.engine.device == "cpu"
    finally:
        first.close()
        handler.get_handler.cache_clear()


def test_handle_uses_process_engine(uploads: dict[str, bytes]) -> None:
    res = handler.handle(SynthRequest.model_validate(REQUEST))
    assert all(r.ok for r in res.results)
    assert len(uploads) == 2


def test_handle_with_explicit_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[SynthRequest, object]] = []
    monkeypatch.setattr(handler.core, "handle", lambda r, e: seen.append((r, e)) or "res")
    engine = FakeEngine()
    req = SynthRequest.model_validate(REQUEST)
    assert handler.handle(req, engine) == "res"
    assert seen == [(req, engine)]


def test_runpod_handler_success(uploads: dict[str, bytes]) -> None:
    out = runpod_entry.runpod_handler({"id": "j1", "input": REQUEST})

    assert "error" not in out
    assert [r["ok"] for r in out["results"]] == [True, True]
    assert out["chars"] == sum(len(i["text"]) for i in REQUEST["items"])
    assert set(uploads) == {"https://m/s1.wav", "https://m/s2.wav"}


def test_runpod_handler_invalid_input(uploads: dict[str, bytes]) -> None:
    out = runpod_entry.runpod_handler({"id": "j1", "input": {"engine": "fake"}})
    assert out["error"].startswith("invalid_request:")
    assert not uploads


def test_runpod_handler_engine_mismatch(uploads: dict[str, bytes]) -> None:
    out = runpod_entry.runpod_handler({"id": "j1", "input": {**REQUEST, "engine_version": "9"}})
    assert out["error"].startswith("engine_mismatch:")


def test_server_local(monkeypatch: pytest.MonkeyPatch, uploads: dict[str, bytes]) -> None:
    monkeypatch.setenv("TTS_ENDPOINT_TOKEN", "tok")
    server_local = importlib.reload(importlib.import_module("server_local"))
    client = TestClient(server_local.app)

    assert client.get("/healthz").json() == {
        "status": "ok",
        "engine": "fake",
        "engine_version": "1",
    }
    assert client.post("/synth", json=REQUEST).status_code == 401
    resp = client.post("/synth", json=REQUEST, headers={"Authorization": "Bearer tok"})
    assert resp.status_code == 200
    assert [r["ok"] for r in resp.json()["results"]] == [True, True]
    bad = client.post(
        "/synth", json={**REQUEST, "engine": "other"}, headers={"Authorization": "Bearer tok"}
    )
    assert (bad.status_code, bad.json()["error"]) == (409, "engine_mismatch")


def test_modal_entry_imports_without_sdk() -> None:
    modal_entry = importlib.import_module("modal_entry")
    if importlib.util.find_spec("modal") is None:
        assert modal_entry.app is None
    assert callable(modal_entry.build_app)
