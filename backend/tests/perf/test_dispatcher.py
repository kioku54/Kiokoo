"""Dispatcher overhead and time to first listen (T4 §3).

A 450k-char / 25-chapter book is parsed by the real handler; chapters are ~18k chars (~21 min
of audio at 14 chars/s). The endpoint is :class:`SleepyEndpoint`: GPU time is simulated as
``RTF x audio`` (compressed by ``time_scale`` in the sweeps) and real WAVs are PUT to MinIO.

* sweep: one chapter per (batch size, inflight) config with a fresh voice (nothing cached);
  dispatcher overhead = chapter wall time - time spent inside endpoint calls;
* cached re-run: the same chapter again, every segment already in the cache;
* time to first listen: real workers (worker + dispatcher roles, LISTEN wakeups, default
  polling) from "render confirmed" to chapter 1 ``done``, at RTF 0.05 in real time.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import session_scope
from app.core.storage import Storage
from app.dispatch.dispatcher import find_missing, override_endpoint_client, synth_chapter
from app.jobs import queue
from app.jobs.registry import FINAL_FAILURE_HOOKS, JobContext, load_handlers
from app.jobs.worker import ROLE_KINDS, Role, Worker
from app.models import ChapterAudio, ChapterAudioStatus, JobKind
from app.render.plan import load_chapter_plan
from tests.perf.fake_endpoint import CHARS_PER_AUDIO_S, SleepyEndpoint
from tests.perf.helpers import parse_now, start_render
from tests.perf.synthetic import synthetic_epub

pytestmark = [pytest.mark.perf, pytest.mark.integration]

SM = async_sessionmaker[AsyncSession]
DISPATCHER = ROLE_KINDS[Role.DISPATCHER]
SWEEP_SCALE = 0.1  # GPU time compressed 10x in the sweeps


def _settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # pyright: ignore[reportCallIssue]


async def _synth_one(
    sm: SM, storage: Storage, settings: Settings, client: SleepyEndpoint
) -> tuple[float, int]:
    job = await queue.claim(sm, DISPATCHER, "perf")
    assert job is not None
    ctx = JobContext(job=job, sessionmaker=sm, storage=storage, settings=settings)
    started = time.perf_counter()
    await synth_chapter(ctx, client)
    return time.perf_counter() - started, job.id


async def test_dispatcher_overhead(
    perf_sm: SM, minio_storage: Storage, record: Callable[[str, dict[str, Any]], None]
) -> None:
    sm, storage = perf_sm, minio_storage
    data, _ = synthetic_epub(chapters=25, total_chars=450_000, seed=3)
    book_id = await parse_now(sm, storage, _settings(), data)

    configs = [
        (0.05, 8, 1),
        (0.05, 16, 1),
        (0.05, 32, 1),
        (0.05, 64, 1),
        (0.05, 32, 2),
        (0.3, 32, 1),
    ]
    out: dict[str, Any] = {}
    first: tuple[Any, Any, Any] | None = None
    for seed, (rtf, batch, inflight) in enumerate(configs, start=100):
        scale = SWEEP_SCALE if rtf <= 0.05 else SWEEP_SCALE / 5
        render_id, ids = await start_render(sm, book_id, seed=seed, chapters=[1], default=False)
        client = SleepyEndpoint(rtf=rtf, time_scale=scale)
        settings = _settings(tts_batch_size=batch, tts_max_inflight=inflight)
        wall, _ = await _synth_one(sm, storage, settings, client)
        await client.aclose()
        async with sm() as s:
            status = await s.scalar(
                select(ChapterAudio.status).where(
                    ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == ids[1]
                )
            )
            plan = await load_chapter_plan(s, render_id, ids[1])
        assert status is ChapterAudioStatus.ASSEMBLING
        calls = client.calls
        in_calls = sum(c.wall_s for c in calls)
        gpu = sum(c.gpu_s for c in calls)
        audio_s = plan.total_chars / CHARS_PER_AUDIO_S
        # With inflight > 1 calls overlap: count the dispatcher-side time as wall - gpu/inflight.
        overhead = wall - in_calls if inflight == 1 else wall - gpu / inflight
        put = sum(c.put_s for c in calls)
        out[f"rtf{rtf}_batch{batch}_inflight{inflight}"] = {
            "segments": len(plan.segments),
            "chars": plan.total_chars,
            "audio_min": round(audio_s / 60, 1),
            "batches": len(calls),
            "time_scale": scale,
            "wall_s": round(wall, 2),
            "simulated_gpu_s": round(gpu, 2),
            "endpoint_wav_put_s": round(put, 2),
            "dispatcher_overhead_s": round(overhead, 3),
            "dispatcher_overhead_per_batch_ms": round(overhead / max(1, len(calls)) * 1000, 1),
            # Real time at this RTF: unscaled GPU time / inflight + overheads measured here.
            "projected_chapter_s_real_time": round(
                gpu / scale / inflight + (put if inflight == 1 else put / inflight) + overhead, 1
            ),
            # Duplicate texts (same segment_key) are rendered once, so this is below rtf*audio.
            "pure_synth_s_real_time": round(gpu / scale / inflight, 1),
        }
        if seed == 100:  # cached re-run of the first config: every HEAD hits
            first = (render_id, ids[1], plan)

    assert first is not None
    render_id, chapter_id, plan = first
    async with session_scope(sm) as s:
        await s.execute(
            update(ChapterAudio)
            .where(ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id)
            .values(status=ChapterAudioStatus.PENDING)
        )
        await queue.enqueue_unique(
            s,
            JobKind.SYNTH_CHAPTER,
            {"render_id": str(render_id), "chapter_id": str(chapter_id)},
            priority=101,
            render_id=render_id,
            chapter_id=chapter_id,
        )
    client = SleepyEndpoint(rtf=0.05)
    wall, _ = await _synth_one(sm, storage, _settings(), client)
    await client.aclose()
    assert not client.calls
    started = time.perf_counter()
    missing = await find_missing(storage, plan.segments, _settings().tts_head_concurrency)
    heads = time.perf_counter() - started
    assert not missing
    out["cached_rerun"] = {
        "segments": len(plan.segments),
        "wall_s": round(wall, 3),
        "head_all_segments_s": round(heads, 3),
    }
    record("dispatcher", out)
    for name, row in out.items():
        if name != "cached_rerun":
            assert row["dispatcher_overhead_s"] < 30


async def test_time_to_first_listen(
    perf_engine: AsyncEngine,
    perf_sm: SM,
    minio_storage: Storage,
    record: Callable[[str, dict[str, Any]], None],
) -> None:
    """Real time, RTF 0.05: confirm -> chapter 1 playable (``chapter_audio`` done)."""
    sm, storage = perf_sm, minio_storage
    settings = _settings()  # production defaults: batch 32, inflight 1, polling 0.5-5 s
    data, _ = synthetic_epub(chapters=25, total_chars=450_000, seed=5)
    book_id = await parse_now(sm, storage, settings, data)
    url = perf_engine.url.render_as_string(hide_password=False)
    handlers = load_handlers()
    workers = [
        Worker(
            kinds=ROLE_KINDS[role],
            sessionmaker=sm,
            storage=storage,
            settings=settings,
            handlers=handlers,
            on_final_failure=FINAL_FAILURE_HOOKS,
            listen=url,
            name=f"ttfl-{role}",
        )
        for role in (Role.WORKER, Role.DISPATCHER)
    ]
    client = SleepyEndpoint(rtf=0.05, time_scale=1.0)
    seen: dict[str, float] = {}
    with override_endpoint_client(client):
        tasks = [asyncio.create_task(w.run()) for w in workers]
        try:
            await asyncio.sleep(1)  # workers idle and listening, as in production
            t0 = time.perf_counter()
            render_id, ids = await start_render(sm, book_id, seed=1)
            while True:
                async with sm() as s:
                    status = await s.scalar(
                        select(ChapterAudio.status).where(
                            ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == ids[0]
                        )
                    )
                assert status is not None
                seen.setdefault(status.value, time.perf_counter() - t0)
                if status is ChapterAudioStatus.DONE:
                    break
                assert time.perf_counter() - t0 < 600
                await asyncio.sleep(0.1)
        finally:
            for w in workers:
                w.stop()
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 60)
            await client.aclose()
    async with sm() as s:
        plan = await load_chapter_plan(s, render_id, ids[0])
    audio_s = plan.total_chars / CHARS_PER_AUDIO_S
    first_calls = client.calls[: -(-len(plan.segments) // settings.tts_batch_size)]
    gpu = sum(c.gpu_s for c in first_calls)
    record(
        "time_to_first_listen",
        {
            "rtf": 0.05,
            "chapter_chars": plan.total_chars,
            "chapter_segments": len(plan.segments),
            "chapter_audio_min": round(audio_s / 60, 1),
            "pure_synth_s": round(gpu, 1),
            "to_synthesizing_s": round(seen.get("synthesizing", float("nan")), 2),
            "to_assembling_s": round(seen.get("assembling", float("nan")), 2),
            "to_done_s": round(seen["done"], 2),
            "assemble_phase_s": round(seen["done"] - seen.get("assembling", seen["done"]), 2),
            "target": "within minutes (Part II §1); ~1 min synth at RTF 0.05 (Part II §2)",
        },
    )
    assert seen["done"] < 300
