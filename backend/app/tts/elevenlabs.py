"""ElevenLabs text-to-speech as a ``TTSEngine`` (the default engine; architecture Part I §4).

One HTTP request per text::

    POST {base_url}/v1/text-to-speech/{voice_id}?output_format=pcm_24000
    xi-api-key: <key>
    {"text", "model_id", "language_code", "seed", "apply_text_normalization": "off",
     "voice_settings"?}

returns raw PCM16 LE mono at 24 kHz; the ``character-cost`` response header is the number of
credits billed. Texts are already normalized by ``app.textnorm`` (numbers, dates,
abbreviations), so the provider's own normalization is off.

Voice params (``Voice.params``, part of the ``voice_key``): ``voice_id`` and ``model_id``
(required), ``seed`` (default 0), optional ``voice_settings`` (passed through) and
``language_code`` (default ``"vi"``).

Runs in the dispatcher process (``app.dispatch.client.RoutingClient``), not on a GPU endpoint.
``synthesize`` sends up to ``max_concurrency`` requests at once from a thread pool with a
synchronous ``httpx.Client``.

Errors, per text:

* 429 / 5xx / network errors are retried up to ``max_attempts`` times with exponential backoff
  (``Retry-After`` honoured, each wait capped at ``max_retry_wait_s``);
* 401/402/403 (credits used up, invalid or missing key) abort the batch: no new requests are
  started and ``synthesize`` raises ``EngineRequestError(quota_exceeded | auth_failed,
  retryable=False)``, so the render fails visibly instead of becoming silence;
* 404 on the voice: ``EngineRequestError(voice_unavailable, retryable=False)``;
* other 4xx (a text the API refuses): only that text fails (``EngineError``);
* still unavailable after the retries: ``EngineRequestError(engine_unavailable,
  retryable=True)``; the dispatcher waits and resends.

Never paying twice for the same audio: ``SynthHandler`` re-synthesizes item by item when a
batch raises, and the dispatcher resends items whose upload failed. Successful audio is
therefore kept in an in-memory LRU (``cache_bytes``, int16) keyed by everything the API sees
(model, voice, seed, voice_settings, language, text) and served from there by later calls: a
batch that fails half-way re-requests only the texts that did not succeed. The anomaly
re-render (``seed + 1``) is a different key: it is billed, deliberately. The cache lives as
long as the process; after a restart the segment cache in MinIO prevents re-renders.

The API key is held as a ``SecretStr`` and only ever put in the request header; logs carry
lengths, costs and timings, never the key or the text.
"""

from __future__ import annotations

import email.utils
import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import numpy as np
from prometheus_client import Counter
from pydantic import SecretStr

from app.core.config import Settings
from app.core.logging import get_logger
from app.tts.base import Audio, EngineError, EngineRequestError, Voice, VoiceState
from app.tts.keys import canonical_json
from app.tts.protocol import (
    AUTH_FAILED,
    ENGINE_UNAVAILABLE,
    INVALID_REQUEST,
    QUOTA_EXCEEDED,
    VOICE_UNAVAILABLE,
)

log = get_logger(__name__)

SAMPLE_RATE = 24_000
OUTPUT_FORMAT = f"pcm_{SAMPLE_RATE}"
DEFAULT_LANGUAGE = "vi"

TTS_CREDITS = Counter(
    "kioku_tts_credits", "Provider credits billed for TTS requests", ["engine", "model"]
)
TTS_PROVIDER_REQUESTS = Counter(
    "kioku_tts_provider_requests", "TTS provider HTTP requests by outcome", ["engine", "outcome"]
)

_RETRYABLE_STATUS = frozenset({408, 425, 429})
_QUOTA_STATUSES = frozenset({"quota_exceeded", "payment_required", "insufficient_credits"})


@dataclass(frozen=True, slots=True)
class _Params:
    voice_id: str
    model_id: str
    seed: int
    language_code: str
    voice_settings: Mapping[str, Any] | None

    @classmethod
    def parse(cls, params: Mapping[str, Any]) -> _Params:
        voice_id = params.get("voice_id")
        model_id = params.get("model_id")
        if not isinstance(voice_id, str) or not voice_id:
            raise EngineRequestError(INVALID_REQUEST, "voice params need voice_id", retryable=False)
        if not isinstance(model_id, str) or not model_id:
            raise EngineRequestError(INVALID_REQUEST, "voice params need model_id", retryable=False)
        settings = params.get("voice_settings")
        if settings is not None and not isinstance(settings, Mapping):
            raise EngineRequestError(
                INVALID_REQUEST, "voice_settings must be an object", retryable=False
            )
        return cls(
            voice_id=voice_id,
            model_id=model_id,
            seed=int(params.get("seed") or 0),
            language_code=str(params.get("language_code") or DEFAULT_LANGUAGE),
            voice_settings=settings,
        )

    def body(self, text: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "text": text,
            "model_id": self.model_id,
            "language_code": self.language_code,
            "seed": self.seed,
            "apply_text_normalization": "off",
        }
        if self.voice_settings is not None:
            body["voice_settings"] = dict(self.voice_settings)
        return body

    def cache_key(self, text: str) -> str:
        material = canonical_json(
            [self.model_id, self.voice_id, self.seed, self.language_code, self.voice_settings, text]
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


class _AudioCache:
    """Thread-safe LRU of PCM16 bytes, bounded by total size."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> bytes | None:
        with self._lock:
            pcm = self._items.get(key)
            if pcm is not None:
                self._items.move_to_end(key)
            return pcm

    def put(self, key: str, pcm: bytes) -> None:
        if len(pcm) > self.max_bytes:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._size -= len(old)
            self._items[key] = pcm
            self._size += len(pcm)
            while self._size > self.max_bytes:
                _, evicted = self._items.popitem(last=False)
                self._size -= len(evicted)

    def __len__(self) -> int:
        return len(self._items)


class _Abort(Exception):
    """A sibling request hit a fatal error: this text was not sent."""


def pcm16_to_float32(pcm: bytes) -> Audio:
    """Little-endian signed 16-bit mono PCM -> float32 in [-1, 1)."""
    if len(pcm) % 2:
        raise EngineError(f"PCM payload has an odd length ({len(pcm)} bytes)")
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


class ElevenLabsEngine:
    name = "elevenlabs"
    version = "1"
    sample_rate = SAMPLE_RATE
    # The dispatcher sends segments of at most settings.segment_max_chars (200); the API takes
    # far more per request, this is only a guard.
    max_chars = 2000
    supports_clone = False

    def __init__(
        self,
        api_key: SecretStr | None,
        *,
        base_url: str = "https://api.elevenlabs.io",
        max_concurrency: int = 3,
        timeout_s: float = 120.0,
        max_attempts: int = 5,
        backoff_s: float = 1.0,
        max_retry_wait_s: float = 30.0,
        cache_bytes: int = 64 * 1024 * 1024,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_concurrency = max(1, max_concurrency)
        self.timeout_s = timeout_s
        self.max_attempts = max(1, max_attempts)
        self.backoff_s = backoff_s
        self.max_retry_wait_s = max_retry_wait_s
        self.cache = _AudioCache(cache_bytes)
        self._transport = transport
        self._sleep = sleep
        self._http: httpx.Client | None = None
        self._http_lock = threading.Lock()
        # Bounds requests across concurrent synthesize calls on this instance too.
        self._slots = threading.BoundedSemaphore(self.max_concurrency)

    @classmethod
    def from_settings(cls, settings: Settings) -> ElevenLabsEngine:
        return cls(
            settings.elevenlabs_api_key,
            base_url=settings.elevenlabs_base_url,
            max_concurrency=settings.elevenlabs_max_concurrency,
            timeout_s=settings.elevenlabs_timeout_s,
            max_attempts=settings.elevenlabs_max_attempts,
            max_retry_wait_s=settings.elevenlabs_max_retry_wait_s,
            cache_bytes=settings.elevenlabs_cache_mb * 1024 * 1024,
        )

    def __repr__(self) -> str:
        configured = "configured" if self._key() else "missing"
        return f"ElevenLabsEngine(base_url={self.base_url!r}, api_key=<{configured}>)"

    def _key(self) -> str:
        return self._api_key.get_secret_value().strip() if self._api_key else ""

    # --- TTSEngine ----------------------------------------------------------------------

    def load(self, device: str) -> None:
        """No model to load: only checks that a key is configured (no network call)."""
        self._client()

    def close(self) -> None:
        with self._http_lock:
            if self._http is not None:
                self._http.close()
                self._http = None

    def prepare_voice(self, voice: Voice) -> VoiceState:
        _Params.parse(voice.params)  # fail fast on a misconfigured voice
        return VoiceState(voice_key=voice.voice_key, params=dict(voice.params))

    def synthesize(self, texts: list[str], voice: VoiceState) -> list[Audio]:
        params = _Params.parse(voice.params)
        if not texts:
            return []
        abort = threading.Event()
        workers = min(self.max_concurrency, len(texts))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="elevenlabs") as pool:
            outcomes = list(pool.map(lambda t: self._one(t, params, abort), texts))

        fatal = [o for o in outcomes if isinstance(o, EngineRequestError) and not o.retryable]
        if fatal:
            raise fatal[0]
        unavailable = [o for o in outcomes if isinstance(o, EngineRequestError)]
        if unavailable:
            raise unavailable[0]
        failed = [o for o in outcomes if isinstance(o, Exception)]
        if failed:
            # SynthHandler retries item by item; the successes come from the cache.
            raise EngineError(f"{len(failed)}/{len(texts)} texts failed: {failed[0]}")
        return [o for o in outcomes if not isinstance(o, Exception)]

    # --- one text -----------------------------------------------------------------------

    def _one(self, text: str, params: _Params, abort: threading.Event) -> Audio | Exception:
        key = params.cache_key(text)
        cached = self.cache.get(key)
        if cached is not None:
            TTS_PROVIDER_REQUESTS.labels(self.name, "cache_hit").inc()
            return pcm16_to_float32(cached)
        try:
            pcm = self._fetch(text, params, abort)
        except EngineRequestError as exc:
            if not exc.retryable:
                abort.set()
            return exc
        except (EngineError, _Abort) as exc:
            return exc
        self.cache.put(key, pcm)
        try:
            return pcm16_to_float32(pcm)
        except EngineError as exc:
            return exc

    def _fetch(self, text: str, params: _Params, abort: threading.Event) -> bytes:
        http = self._client()
        url = f"/v1/text-to-speech/{params.voice_id}"
        last = "no attempt"
        for attempt in range(1, self.max_attempts + 1):
            if abort.is_set():
                raise _Abort()
            started = time.perf_counter()
            with self._slots:
                if abort.is_set():
                    raise _Abort()
                try:
                    resp = http.post(
                        url, params={"output_format": OUTPUT_FORMAT}, json=params.body(text)
                    )
                except httpx.TransportError as exc:
                    resp, last = None, type(exc).__name__
            elapsed = time.perf_counter() - started
            if resp is not None:
                if resp.is_success:
                    self._count(resp, params, len(text), elapsed)
                    return resp.content
                self._raise_if_final(resp, params)
                last = f"HTTP {resp.status_code}"
            TTS_PROVIDER_REQUESTS.labels(self.name, "retry").inc()
            if attempt < self.max_attempts:
                wait = self._wait_s(resp, attempt)
                log.warning(
                    "elevenlabs.retry",
                    error=last,
                    attempt=attempt,
                    wait_s=round(wait, 2),
                    chars=len(text),
                )
                self._sleep(wait)
        raise EngineRequestError(
            ENGINE_UNAVAILABLE,
            f"ElevenLabs unavailable after {self.max_attempts} attempts ({last})",
            retryable=True,
        )

    def _raise_if_final(self, resp: httpx.Response, params: _Params) -> None:
        """Raise for responses that retrying cannot fix; return for retryable ones."""
        code = resp.status_code
        if code >= 500 or code in _RETRYABLE_STATUS:
            if _detail_status(resp) in _QUOTA_STATUSES:
                TTS_PROVIDER_REQUESTS.labels(self.name, QUOTA_EXCEEDED).inc()
                raise EngineRequestError(
                    QUOTA_EXCEEDED, "ElevenLabs credits are used up", retryable=False
                )
            return
        status = _detail_status(resp)
        if status in _QUOTA_STATUSES or code == 402:
            TTS_PROVIDER_REQUESTS.labels(self.name, QUOTA_EXCEEDED).inc()
            raise EngineRequestError(
                QUOTA_EXCEEDED,
                f"ElevenLabs credits are used up (HTTP {code}, {status or 'no detail'})",
                retryable=False,
            )
        if code in (401, 403):
            TTS_PROVIDER_REQUESTS.labels(self.name, AUTH_FAILED).inc()
            raise EngineRequestError(
                AUTH_FAILED,
                f"ElevenLabs refused the API key (HTTP {code}, {status or 'no detail'})",
                retryable=False,
            )
        if code == 404:
            TTS_PROVIDER_REQUESTS.labels(self.name, VOICE_UNAVAILABLE).inc()
            raise EngineRequestError(
                VOICE_UNAVAILABLE,
                f"ElevenLabs voice {params.voice_id} or model {params.model_id} not found",
                retryable=False,
            )
        TTS_PROVIDER_REQUESTS.labels(self.name, "rejected").inc()
        raise EngineError(f"ElevenLabs rejected the text (HTTP {code}, {status or 'no detail'})")

    def _wait_s(self, resp: httpx.Response | None, attempt: int) -> float:
        wait = self.backoff_s * 2 ** (attempt - 1)
        if resp is not None:
            retry_after = _retry_after_s(resp.headers.get("retry-after"))
            if retry_after is not None:
                wait = retry_after
        return max(0.0, min(wait, self.max_retry_wait_s))

    def _count(self, resp: httpx.Response, params: _Params, chars: int, elapsed: float) -> None:
        credits = _float(resp.headers.get("character-cost"))
        TTS_PROVIDER_REQUESTS.labels(self.name, "ok").inc()
        if credits is not None:
            TTS_CREDITS.labels(self.name, params.model_id).inc(credits)
        log.debug(
            "elevenlabs.request",
            model=params.model_id,
            chars=chars,
            credits=credits,
            seconds=round(elapsed, 2),
            audio_bytes=len(resp.content),
        )

    def _client(self) -> httpx.Client:
        key = self._key()
        if not key:
            raise EngineRequestError(
                AUTH_FAILED, "ELEVENLABS_API_KEY is not configured", retryable=False
            )
        with self._http_lock:
            if self._http is None:
                self._http = httpx.Client(
                    base_url=self.base_url,
                    headers={"xi-api-key": key},
                    timeout=httpx.Timeout(self.timeout_s, connect=10.0),
                    transport=self._transport,
                )
            return self._http


def _detail_status(resp: httpx.Response) -> str | None:
    """``detail.status`` of an ElevenLabs error body (``{"detail": {"status", "message"}}``)."""
    try:
        payload = resp.json()
    except ValueError:
        return None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, dict):
        status = detail.get("status") or detail.get("code")
        return str(status) if status else None
    return None


def _retry_after_s(value: str | None) -> float | None:
    if not value:
        return None
    seconds = _float(value)
    if seconds is not None:
        return seconds
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (when - datetime.now(UTC)).total_seconds()


def _float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None
