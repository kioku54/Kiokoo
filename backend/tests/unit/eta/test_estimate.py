"""``app.eta.estimate``: queue simulation, rate fallbacks, rounding and anti-jitter."""

import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.eta.estimate import (
    AssemblingChapter,
    EstimateParams,
    EtaSnapshot,
    SynthJob,
    estimate,
    eta_changed,
    rate_for,
    round_remaining,
)
from app.models import BookStatus

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
BOOK_A, BOOK_B = uuid.uuid4(), uuid.uuid4()
RENDER_A, RENDER_B = uuid.uuid4(), uuid.uuid4()

# 100 chars/s, no overhead, no assembly: a job of N chars takes N/100 seconds.
SIMPLE = EstimateParams(
    rates={("fake", "vk"): 100.0}, assemble_s_per_audio_s=0.0, speech_chars_per_sec=14.0
)


def job(
    idx: int,
    *,
    priority: int = 100,
    chars: int = 1000,
    done: int = 0,
    book: uuid.UUID = BOOK_A,
    render: uuid.UUID = RENDER_A,
    created: int = 0,
    **kw: Any,
) -> SynthJob:
    return SynthJob(
        job_id=hash((render, idx)) & 0xFFFF,
        priority=priority,
        created_at=NOW - timedelta(seconds=1000 - created),
        book_id=book,
        render_id=render,
        chapter_id=uuid.UUID(int=(hash(render) & 0xFFFF) * 1000 + idx),
        chapter_idx=idx,
        total_chars=chars,
        done_chars=done,
        engine=kw.pop("engine", "fake"),
        voice_key=kw.pop("voice_key", "vk"),
        **kw,
    )


def secs(t: datetime | None) -> float:
    assert t is not None
    return (t - NOW).total_seconds()


def test_queue_order_accumulates_by_priority_then_age() -> None:
    jobs = [
        job(1, priority=101, created=1),
        job(0, priority=10),
        job(0, priority=100, book=BOOK_B, render=RENDER_B, created=2),
    ]
    est = estimate(NOW, jobs, SIMPLE)
    by_idx = {(e.render_id, e.chapter_idx): secs(e.synth_done_at) for e in est.chapters.values()}
    assert by_idx[(RENDER_A, 0)] == 10  # priority 10 first
    assert by_idx[(RENDER_B, 0)] == 20  # then priority 100
    assert by_idx[(RENDER_A, 1)] == 30  # then 101
    assert est.render_order == [RENDER_A, RENDER_B]
    assert secs(est.renders[RENDER_A].eta_first_listen) == 10
    assert secs(est.renders[RENDER_A].eta_done) == 30
    assert est.renders[RENDER_B].eta_first_listen is not None


def test_running_job_goes_first_and_counts_only_remaining_chars() -> None:
    jobs = [job(0, priority=1), job(5, priority=105, done=900, running=True)]
    est = estimate(NOW, jobs, SIMPLE)
    chapters = {e.chapter_idx: secs(e.synth_done_at) for e in est.chapters.values()}
    assert chapters == {5: 1, 0: 11}


@pytest.mark.parametrize(
    "flags",
    [{"paused": True}, {"cancelled": True}, {"book_status": BookStatus.REVIEW}],
)
def test_halted_renders_are_skipped(flags: dict[str, Any]) -> None:
    jobs = [
        job(0, priority=10, **flags),
        job(0, priority=100, book=BOOK_B, render=RENDER_B),
    ]
    est = estimate(NOW, jobs, SIMPLE)
    assert RENDER_A not in est.renders
    assert secs(est.renders[RENDER_B].eta_done) == 10  # no time spent on the halted one


def test_rate_fallbacks() -> None:
    params = EstimateParams(
        rates={("e1", "v1"): 100.0, ("e1", "v2"): 300.0}, default_chars_per_sec=7.0
    )
    assert rate_for(params, "e1", "v1") == 100.0
    assert rate_for(params, "e1", "new") == 200.0  # engine average
    assert rate_for(params, "e2", "v1") == 7.0  # configured default


def test_overhead_inflight_and_assembly() -> None:
    params = EstimateParams(
        rates={("fake", "vk"): 100.0},
        job_overhead_s=2.0,
        max_inflight=2,
        assemble_s_per_audio_s=0.5,
        speech_chars_per_sec=10.0,
    )
    est = estimate(NOW, [job(0, chars=1000)], params)
    eta = next(iter(est.chapters.values()))
    assert secs(eta.synth_done_at) == 1000 / 100 / 2 + 2  # inflight halves GPU time
    assert secs(eta.ready_at) == 7 + 0.5 * (1000 / 10)  # + assembly of 100 s of audio


def test_cold_start_added_once_when_idle() -> None:
    params = EstimateParams(
        rates={("fake", "vk"): 100.0},
        cold_start_s=60,
        endpoint_idle=True,
        assemble_s_per_audio_s=0.0,
    )
    est = estimate(NOW, [job(0), job(1, priority=101)], params)
    assert sorted(secs(e.synth_done_at) for e in est.chapters.values()) == [70, 80]
    # A running job means the endpoint is warm: no cold start.
    est = estimate(NOW, [job(0, running=True)], params)
    assert secs(next(iter(est.chapters.values())).synth_done_at) == 10


def test_assembling_chapters_and_first_listen() -> None:
    params = EstimateParams(rates={("fake", "vk"): 100.0}, assemble_s_per_audio_s=0.1)
    asm = AssemblingChapter(BOOK_A, RENDER_A, uuid.uuid4(), 0, 1400, NOW - timedelta(seconds=5))
    est = estimate(NOW, [job(1, priority=101)], params, [asm])
    render = est.renders[RENDER_A]
    assert secs(render.eta_first_listen) == 5  # since + 0.1 * 100 s of audio
    assert render.eta_done is not None and secs(render.eta_done) > 10


def test_first_listen_none_when_chapter_0_not_rendering() -> None:
    est = estimate(NOW, [job(3)], SIMPLE)
    assert est.renders[RENDER_A].eta_first_listen is None


def test_time_window_hook() -> None:
    calls: list[float] = []

    def advance(start: datetime, seconds: float) -> datetime:
        calls.append(seconds)
        return start + timedelta(seconds=seconds * 2)

    est = estimate(NOW, [job(0)], SIMPLE, advance=advance)
    assert secs(next(iter(est.chapters.values())).synth_done_at) == 20
    assert calls


def test_hundreds_of_jobs_are_fast() -> None:
    jobs = [
        job(i % 50, priority=100 + i, render=uuid.UUID(int=i // 50), created=i) for i in range(500)
    ]
    started = time.perf_counter()
    est = estimate(NOW, jobs, SIMPLE)
    assert time.perf_counter() - started < 0.05
    assert len(est.renders) == 10


@pytest.mark.parametrize(
    ("seconds", "rounded"),
    [
        (0, 0),
        (10, 300),  # never "0 min" while work remains
        (449, 300),
        (451, 600),
        (3599, 3600),
        (3600 + 290, 3600),
        (3600 + 310, 4200),
        (2 * 3600 + 9 * 60, 2 * 3600 + 600),  # 2h09 -> 2h10
    ],
)
def test_round_remaining(seconds: float, rounded: int) -> None:
    assert round_remaining(seconds) == rounded


def _snap(done_s: float | None, first_s: float | None = None) -> EtaSnapshot:
    def at(s: float | None) -> datetime | None:
        return None if s is None else NOW + timedelta(seconds=s)

    return EtaSnapshot(at(first_s), at(done_s))


def test_anti_jitter() -> None:
    hours = 3 * 3600
    assert eta_changed(None, _snap(hours), NOW)
    # 3 h left: 4 min is under both 5 min and 10 % -> keep showing the old one.
    assert not eta_changed(_snap(hours), _snap(hours + 240), NOW)
    assert eta_changed(_snap(hours), _snap(hours + 360), NOW)  # > 5 min
    # 20 min left: 3 min is > 10 % of the remaining time.
    assert eta_changed(_snap(1200), _snap(1380), NOW)
    assert not eta_changed(_snap(1200), _snap(1260), NOW)
    # Appearing / disappearing always counts.
    assert eta_changed(_snap(None), _snap(1200), NOW)
    assert eta_changed(_snap(1200), _snap(None), NOW)
    # First-listen time is checked too.
    assert eta_changed(_snap(hours, 600), _snap(hours, 1200), NOW)
