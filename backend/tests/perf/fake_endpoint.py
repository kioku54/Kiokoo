"""A TTS endpoint stand-in that costs what a GPU would: ``RTF x audio seconds`` of sleep.

It implements :class:`app.dispatch.client.EndpointClient`: for each batch it sleeps
``rtf * audio_s * time_scale`` (the simulated GPU time, reported as ``gpu_seconds``), then
PUTs a real PCM16 24 kHz WAV of the right duration (14 chars/s) to every presigned URL, as the
real endpoint does. ``time_scale`` < 1 compresses GPU time so sweeps stay short; dispatcher
overheads are absolute and are not scaled.
"""

import asyncio
import time
from dataclasses import dataclass, field

import httpx

from app.tts.handler import WAV_CONTENT_TYPE
from app.tts.protocol import ItemResult, SynthRequest, SynthResponse
from tests.perf.synthetic import wav_bytes

CHARS_PER_AUDIO_S = 14.0


@dataclass
class CallStats:
    wall_s: float
    gpu_s: float
    put_s: float
    items: int
    chars: int


@dataclass
class SleepyEndpoint:
    rtf: float
    time_scale: float = 1.0
    put_concurrency: int = 8
    calls: list[CallStats] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=60)
        self._sem = asyncio.Semaphore(self.put_concurrency)

    async def _put(self, url: str, seconds: float, offset: int) -> None:
        body = await asyncio.to_thread(wav_bytes, seconds, offset=offset)
        async with self._sem:
            resp = await self._http.put(
                url, content=body, headers={"Content-Type": WAV_CONTENT_TYPE}
            )
        resp.raise_for_status()

    async def run(self, req: SynthRequest, *, timeout: float) -> SynthResponse:  # noqa: ASYNC109
        started = time.perf_counter()
        durations = [len(item.text) / CHARS_PER_AUDIO_S for item in req.items]
        gpu = self.rtf * sum(durations) * self.time_scale
        await asyncio.sleep(gpu)
        put_started = time.perf_counter()
        await asyncio.gather(
            *(
                self._put(item.put_url, d, offset=i * 7919)
                for i, (item, d) in enumerate(zip(req.items, durations, strict=True))
            )
        )
        put_s = time.perf_counter() - put_started
        chars = sum(len(item.text) for item in req.items)
        self.calls.append(
            CallStats(time.perf_counter() - started, gpu, put_s, len(req.items), chars)
        )
        return SynthResponse(
            results=[
                ItemResult(segment_key=item.segment_key, ok=True, duration_ms=round(d * 1000))
                for item, d in zip(req.items, durations, strict=True)
            ],
            chars=chars,
            gpu_seconds=gpu,
        )

    async def aclose(self) -> None:
        await self._http.aclose()
