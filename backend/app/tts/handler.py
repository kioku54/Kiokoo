"""Batch synthesis: the core of the TTS endpoint (architecture Part II §4).

``SynthHandler.handle(request)`` turns one ``SynthRequest`` into WAVs PUT to presigned URLs:

1. Check that the request targets this engine and version (the version is part of every
   ``segment_key``; writing audio from another version would poison the cache).
2. Prepare the voice once per ``voice_key`` (LRU cache), downloading the reference audio via
   its presigned GET URL when given.
3. Synthesize all items in one engine call. If that call fails, synthesize item by item so a
   single bad text fails only its own item. An ``EngineRequestError`` (quota used up, bad API
   key, provider down) is not retried item by item: it fails the whole request with its code.
   Engines that bill per call must make the item-by-item retry free for the texts that
   succeeded in the failed batch (``ElevenLabsEngine`` keeps an LRU of recent audio).
4. Anomaly check: audio whose ``duration_ms / len(text)`` falls outside the configured bounds
   (repeated or dropped words, screeching) is re-rendered once with ``seed + 1``; if it is
   still anomalous the item fails with ``anomalous_duration``.
5. Encode each audio as WAV PCM16 mono and PUT it, with retries. Upload failures fail only
   their item.

The handler never touches Postgres. It is used by the serverless endpoint (``tts-endpoint/``),
by the local dev server (``app.tts.server``) and in-process by tests (``InProcessClient``).
"""

from __future__ import annotations

import io
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import httpx
import numpy as np
import soundfile as sf

from app.core.logging import get_logger
from app.tts.base import Audio, EngineRequestError, TTSEngine, Voice, VoiceState
from app.tts.protocol import (
    ANOMALOUS_DURATION,
    ENGINE_MISMATCH,
    SYNTHESIS_FAILED,
    TEXT_TOO_LONG,
    UPLOAD_FAILED,
    VOICE_UNAVAILABLE,
    ItemResult,
    SynthItem,
    SynthRequest,
    SynthRequestError,
    SynthResponse,
    VoiceSpec,
)

log = get_logger(__name__)

WAV_CONTENT_TYPE = "audio/wav"
_RETRYABLE_STATUS = {408, 425, 429}


@dataclass(frozen=True, slots=True)
class HandlerConfig:
    # Anomaly bounds in milliseconds of audio per character of text. The defaults suit the
    # fake engine (~71 ms/char) and ElevenLabs eleven_v4 on Vietnamese (~66 ms/char measured):
    # a 3-4x margin on each side, so only real glitches (dropped or looped text) trigger the
    # re-render, which a paid engine bills again.
    min_ms_per_char: float = 20.0
    max_ms_per_char: float = 250.0
    # Very short texts ("Ồ.") have a noisy ratio; they are not checked.
    anomaly_min_chars: int = 10
    http_attempts: int = 3
    http_backoff_s: float = 0.5
    http_timeout_s: float = 60.0
    upload_concurrency: int = 8
    voice_cache_size: int = 8


@dataclass(frozen=True, slots=True)
class _Failure:
    message: str


def encode_wav(audio: Audio, sample_rate: int) -> bytes:
    """WAV, PCM 16-bit mono. Deterministic: same samples give the same bytes."""
    buf = io.BytesIO()
    sf.write(buf, np.clip(audio, -1.0, 1.0), sample_rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def duration_ms(audio: Audio, sample_rate: int) -> int:
    return round(audio.shape[0] * 1000 / sample_rate)


class SynthHandler:
    """Owns one loaded engine, its voice cache and an HTTP client for presigned URLs.

    ``handle`` is serialized with a lock: one engine instance runs one batch at a time.
    """

    def __init__(
        self,
        engine: TTSEngine,
        *,
        config: HandlerConfig | None = None,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.engine = engine
        self.config = config or HandlerConfig()
        self._http = http or httpx.Client(timeout=self.config.http_timeout_s)
        self._sleep = sleep
        self._voices: OrderedDict[str, VoiceState] = OrderedDict()
        self._lock = threading.Lock()

    def close(self) -> None:
        self._http.close()

    def handle(self, request: SynthRequest) -> SynthResponse:
        with self._lock:
            return self._handle(request)

    # --- steps ------------------------------------------------------------------------

    def _handle(self, request: SynthRequest) -> SynthResponse:
        engine = self.engine
        if (request.engine, request.engine_version) != (engine.name, engine.version):
            raise SynthRequestError(
                ENGINE_MISMATCH,
                f"request wants {request.engine}@{request.engine_version}, "
                f"endpoint runs {engine.name}@{engine.version}",
                retryable=False,
            )
        voice = self._voice_state(request.voice)
        items = request.items
        results: dict[int, ItemResult] = {}
        audio: dict[int, Audio] = {}

        todo: list[int] = []
        for i, item in enumerate(items):
            if len(item.text) > engine.max_chars:
                msg = f"{len(item.text)} > max_chars {engine.max_chars}"
                results[i] = _failed(item, f"{TEXT_TOO_LONG}: {msg}")
            else:
                todo.append(i)

        rendered, gpu_seconds = self._synthesize([items[i].text for i in todo], voice)
        for i, out in zip(todo, rendered, strict=True):
            if isinstance(out, _Failure):
                results[i] = _failed(items[i], f"{SYNTHESIS_FAILED}: {out.message}")
            else:
                audio[i] = out

        anomalous = [i for i in sorted(audio) if self._is_anomalous(items[i].text, audio[i])]
        if anomalous:
            seed = int(voice.params.get("seed") or 0)
            retry_voice = voice.with_params(seed=seed + 1)
            rerendered, dt = self._synthesize([items[i].text for i in anomalous], retry_voice)
            gpu_seconds += dt
            for i, out in zip(anomalous, rerendered, strict=True):
                if isinstance(out, np.ndarray) and not self._is_anomalous(items[i].text, out):
                    audio[i] = out
                    continue
                last = out if isinstance(out, np.ndarray) else audio[i]
                results[i] = ItemResult(
                    segment_key=items[i].segment_key,
                    ok=False,
                    duration_ms=duration_ms(last, engine.sample_rate),
                    error=ANOMALOUS_DURATION,
                )
                del audio[i]
            log.warning(
                "tts.anomalous_duration",
                voice_key=voice.voice_key,
                rerendered=len(anomalous),
                still_failed=sum(1 for i in anomalous if i not in audio),
            )

        if audio:
            workers = min(self.config.upload_concurrency, len(audio))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                uploaded = pool.map(lambda i: (i, self._upload(items[i], audio[i])), audio)
                results.update(uploaded)

        ordered = [results[i] for i in range(len(items))]
        chars = sum(len(item.text) for item, r in zip(items, ordered, strict=True) if r.ok)
        return SynthResponse(results=ordered, chars=chars, gpu_seconds=gpu_seconds)

    def _voice_state(self, spec: VoiceSpec) -> VoiceState:
        cached = self._voices.get(spec.voice_key)
        if cached is not None:
            self._voices.move_to_end(spec.voice_key)
            return cached

        ref_audio: bytes | None = None
        if spec.ref_audio_url:
            try:
                ref_audio = self._request("GET", spec.ref_audio_url).content
            except httpx.HTTPError as exc:
                raise SynthRequestError(
                    VOICE_UNAVAILABLE,
                    f"reference audio download failed ({_describe(exc)})",
                    retryable=True,
                ) from exc
        voice = Voice(
            voice_key=spec.voice_key,
            params=dict(spec.params),
            ref_audio=ref_audio,
            ref_transcript=spec.ref_transcript,
        )
        try:
            state = self.engine.prepare_voice(voice)
        except EngineRequestError as exc:
            raise _request_error(exc) from exc
        except Exception as exc:
            raise SynthRequestError(
                VOICE_UNAVAILABLE, f"prepare_voice failed: {exc}", retryable=True
            ) from exc

        self._voices[spec.voice_key] = state
        while len(self._voices) > self.config.voice_cache_size:
            self._voices.popitem(last=False)
        return state

    def _synthesize(
        self, texts: list[str], voice: VoiceState
    ) -> tuple[list[Audio | _Failure], float]:
        """Synthesize ``texts`` in one call; on failure, isolate the bad items one by one."""
        if not texts:
            return [], 0.0
        start = time.perf_counter()
        results: list[Audio | _Failure]
        try:
            out = self.engine.synthesize(texts, voice)
            if len(out) != len(texts):
                raise RuntimeError(f"engine returned {len(out)} audios for {len(texts)} texts")
            results = [_check_audio(a) for a in out]
        except EngineRequestError as exc:
            raise _request_error(exc) from exc
        except Exception as exc:
            if len(texts) == 1:
                results = [_Failure(str(exc))]
            else:
                log.warning("tts.batch_failed", error=str(exc), size=len(texts))
                results = [self._synthesize_one(text, voice) for text in texts]
        return results, time.perf_counter() - start

    def _synthesize_one(self, text: str, voice: VoiceState) -> Audio | _Failure:
        try:
            (out,) = self.engine.synthesize([text], voice)
        except EngineRequestError as exc:
            raise _request_error(exc) from exc
        except Exception as exc:
            return _Failure(str(exc))
        return _check_audio(out)

    def _is_anomalous(self, text: str, audio: Audio) -> bool:
        cfg = self.config
        if len(text) < cfg.anomaly_min_chars:
            return False
        ms_per_char = duration_ms(audio, self.engine.sample_rate) / len(text)
        return not cfg.min_ms_per_char <= ms_per_char <= cfg.max_ms_per_char

    def _upload(self, item: SynthItem, audio: Audio) -> ItemResult:
        wav = encode_wav(audio, self.engine.sample_rate)
        try:
            self._request(
                "PUT", item.put_url, content=wav, headers={"Content-Type": WAV_CONTENT_TYPE}
            )
        except httpx.HTTPError as exc:
            return _failed(item, f"{UPLOAD_FAILED}: {_describe(exc)}")
        return ItemResult(
            segment_key=item.segment_key,
            ok=True,
            duration_ms=duration_ms(audio, self.engine.sample_rate),
        )

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """HTTP with retries on transport errors, 5xx and 408/425/429."""
        attempts = self.config.http_attempts
        for attempt in range(1, attempts + 1):
            try:
                resp = self._http.request(method, url, **kwargs)
                if resp.status_code < 400:
                    return resp
                retryable = resp.status_code >= 500 or resp.status_code in _RETRYABLE_STATUS
                if not retryable or attempt == attempts:
                    resp.raise_for_status()
            except httpx.TransportError:
                if attempt == attempts:
                    raise
            self._sleep(self.config.http_backoff_s * 2 ** (attempt - 1))
        raise AssertionError("unreachable")


def _check_audio(audio: Any) -> Audio | _Failure:
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim != 1 or arr.shape[0] == 0:
        return _Failure(f"engine returned audio of shape {arr.shape}, expected non-empty mono")
    if not np.all(np.isfinite(arr)):
        return _Failure("engine returned non-finite samples")
    return arr


def _request_error(exc: EngineRequestError) -> SynthRequestError:
    return SynthRequestError(exc.code, exc.message, retryable=exc.retryable)


def _failed(item: SynthItem, error: str) -> ItemResult:
    return ItemResult(segment_key=item.segment_key, ok=False, duration_ms=None, error=error)


def _describe(exc: httpx.HTTPError) -> str:
    # Never include the URL: presigned URLs carry credentials.
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


_handlers: weakref.WeakKeyDictionary[Any, SynthHandler] = weakref.WeakKeyDictionary()
_handlers_lock = threading.Lock()


def handle(request: SynthRequest, engine: TTSEngine) -> SynthResponse:
    """Process one request with ``engine`` (already loaded).

    The ``SynthHandler`` (voice cache, HTTP client) is kept per engine instance for the
    lifetime of that instance, so repeated calls reuse prepared voices.
    """
    with _handlers_lock:
        handler = _handlers.get(engine)
        if handler is None:
            handler = _handlers[engine] = SynthHandler(engine)
    return handler.handle(request)
