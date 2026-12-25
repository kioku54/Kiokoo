"""Completion time estimation (architecture Part II §5): a pure, stateless queue simulation.

The dispatcher claims ``synth_chapter`` jobs one after another in ``(priority, created_at)``
order (running jobs first), so the finish time of every chapter is the sum of the work ahead
of it. Per job::

    render_s = remaining_chars / rate[engine, voice_key] / tts_max_inflight + job_overhead_s

``rate`` falls back to the engine's average, then to a configured default. When the endpoint
has been idle long enough to scale to zero, one cold start is added before the first job.
Assembly runs in parallel on worker-cpu right after synthesis, so a chapter is *ready* at
``synth_done + s_per_audio_s * expected_audio_s``. Jobs of paused or cancelled renders and of
books awaiting confirmation (``review``) are skipped.

Everything here is plain Python over already-loaded rows: a few hundred jobs take a few
milliseconds, so the estimate is recomputed on demand and never stored. Loading the inputs
from Postgres lives in :mod:`app.eta.inputs`.
"""

import math
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.models import BookStatus

# Assembly speed until the first chapter has been assembled (ffmpeg is ~20x real time).
DEFAULT_ASSEMBLE_S_PER_AUDIO_S = 0.05

# Hook for an optional render time window: advance(start, busy_seconds) -> end. The default
# simply adds; a window would skip the hours outside it (not configurable yet).
type Advance = Callable[[datetime, float], datetime]


def _plain_advance(start: datetime, seconds: float) -> datetime:
    return start + timedelta(seconds=seconds)


@dataclass(frozen=True)
class SynthJob:
    """A queued or running ``synth_chapter`` job with what is left of its chapter."""

    job_id: int
    priority: int
    created_at: datetime
    book_id: uuid.UUID
    render_id: uuid.UUID
    chapter_id: uuid.UUID
    chapter_idx: int
    total_chars: int
    done_chars: int
    engine: str
    voice_key: str
    running: bool = False
    paused: bool = False
    cancelled: bool = False
    book_status: BookStatus = BookStatus.READY

    @property
    def remaining_chars(self) -> int:
        return max(0, self.total_chars - self.done_chars)

    @property
    def halted(self) -> bool:
        return self.paused or self.cancelled or self.book_status is BookStatus.REVIEW


@dataclass(frozen=True)
class AssemblingChapter:
    """A chapter whose synthesis is done and whose assembly is queued or running."""

    book_id: uuid.UUID
    render_id: uuid.UUID
    chapter_id: uuid.UUID
    chapter_idx: int
    total_chars: int
    since: datetime  # when it entered ``assembling``


@dataclass(frozen=True)
class EstimateParams:
    rates: Mapping[tuple[str, str], float] = field(default_factory=dict)  # chars per GPU second
    default_chars_per_sec: float = 60.0
    job_overhead_s: float = 0.0  # dispatcher.overhead_s EWMA (per request)
    max_inflight: int = 1  # tts_max_inflight: concurrent requests per job
    cold_start_s: float = 0.0  # added once before the first job if the endpoint is idle
    endpoint_idle: bool = False
    assemble_s_per_audio_s: float = DEFAULT_ASSEMBLE_S_PER_AUDIO_S
    speech_chars_per_sec: float = 14.0


@dataclass(frozen=True)
class ChapterEta:
    book_id: uuid.UUID
    render_id: uuid.UUID
    chapter_id: uuid.UUID
    chapter_idx: int
    synth_done_at: datetime
    ready_at: datetime  # synthesis + assembly: playable from this time


@dataclass(frozen=True)
class RenderEta:
    book_id: uuid.UUID
    render_id: uuid.UUID
    # Chapter idx 0 ready (None if chapter 0 is not being rendered, e.g. already done).
    eta_first_listen: datetime | None
    eta_done: datetime | None  # last estimated chapter ready


@dataclass(frozen=True)
class Estimate:
    now: datetime
    chapters: dict[tuple[uuid.UUID, uuid.UUID], ChapterEta]  # (render_id, chapter_id)
    renders: dict[uuid.UUID, RenderEta]
    render_order: list[uuid.UUID]  # renders by their first job in claim order (= queue order)

    def chapters_per_render(self) -> Counter[uuid.UUID]:
        """Number of chapters with an ETA, by render (one pass; callers look renders up in
        it instead of scanning ``chapters`` once per render)."""
        return Counter(render_id for render_id, _ in self.chapters)


def rate_for(params: EstimateParams, engine: str, voice_key: str) -> float:
    """chars/s for (engine, voice_key), else the engine's average, else the default."""
    rate = params.rates.get((engine, voice_key))
    if rate is None or rate <= 0:
        same_engine = [r for (e, _), r in params.rates.items() if e == engine and r > 0]
        rate = sum(same_engine) / len(same_engine) if same_engine else None
    if rate is None or rate <= 0:
        rate = params.default_chars_per_sec
    return max(rate, 1e-6)


def synth_seconds(params: EstimateParams, engine: str, voice_key: str, chars: int) -> float:
    """GPU time of ``chars`` plus the per-job overhead (inflight requests run in parallel)."""
    work = chars / rate_for(params, engine, voice_key) / max(1, params.max_inflight)
    return work + params.job_overhead_s


def assemble_seconds(params: EstimateParams, total_chars: int) -> float:
    audio_s = total_chars / max(params.speech_chars_per_sec, 1e-6)
    return params.assemble_s_per_audio_s * audio_s


def claim_order(jobs: Iterable[SynthJob]) -> list[SynthJob]:
    """Jobs in the order the dispatcher works on them: running first, then the claim order."""
    return sorted(jobs, key=lambda j: (not j.running, j.priority, j.created_at, j.job_id))


def estimate(
    now: datetime,
    jobs: Sequence[SynthJob],
    params: EstimateParams,
    assembling: Sequence[AssemblingChapter] = (),
    *,
    advance: Advance = _plain_advance,
) -> Estimate:
    chapters: dict[tuple[uuid.UUID, uuid.UUID], ChapterEta] = {}
    order: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()

    for ch in assembling:
        ready = max(now, advance(ch.since, assemble_seconds(params, ch.total_chars)))
        chapters[(ch.render_id, ch.chapter_id)] = ChapterEta(
            ch.book_id, ch.render_id, ch.chapter_id, ch.chapter_idx, ch.since, ready
        )

    active = [j for j in claim_order(jobs) if not j.halted]
    t = now
    if params.endpoint_idle and active and not any(j.running for j in active):
        t = advance(t, params.cold_start_s)
    from_jobs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for job in active:
        key = (job.render_id, job.chapter_id)
        if key in from_jobs:
            continue  # duplicate job for the same chapter: the first one does the work
        from_jobs.add(key)
        t = advance(t, synth_seconds(params, job.engine, job.voice_key, job.remaining_chars))
        ready = advance(t, assemble_seconds(params, job.total_chars))
        chapters[key] = ChapterEta(
            job.book_id, job.render_id, job.chapter_id, job.chapter_idx, t, ready
        )
        if job.render_id not in seen:
            seen.add(job.render_id)
            order.append(job.render_id)

    renders: dict[uuid.UUID, RenderEta] = {}
    by_render: dict[uuid.UUID, list[ChapterEta]] = {}
    for eta in chapters.values():
        by_render.setdefault(eta.render_id, []).append(eta)
    for render_id, etas in by_render.items():
        first = next((e.ready_at for e in etas if e.chapter_idx == 0), None)
        renders[render_id] = RenderEta(
            etas[0].book_id, render_id, first, max(e.ready_at for e in etas)
        )
    return Estimate(now, chapters, renders, order)


# ---- Stable display (Part II §5) --------------------------------------------------------------

ROUND_UNDER_HOUR_S = 5 * 60
ROUND_OVER_HOUR_S = 10 * 60
JITTER_ABS_S = 5 * 60
JITTER_REL = 0.10


def round_remaining(seconds: float) -> int:
    """Under 1 hour round to 5 minutes, otherwise to 10 minutes; anything left is at least one
    step (never "0 min" while work remains)."""
    if seconds <= 0:
        return 0
    step = ROUND_UNDER_HOUR_S if seconds < 3600 else ROUND_OVER_HOUR_S
    return max(step, int(math.floor(seconds / step + 0.5)) * step)


@dataclass(frozen=True)
class EtaSnapshot:
    """What was last shown for one book (server side, for the ``eta`` event)."""

    eta_first_listen: datetime | None
    eta_done: datetime | None


def _moved(prev: datetime | None, new: datetime | None, now: datetime) -> bool:
    if prev is None or new is None:
        return prev is not new
    diff = abs((new - prev).total_seconds())
    remaining = max(0.0, (new - now).total_seconds())
    return diff > JITTER_ABS_S or diff > JITTER_REL * remaining


def eta_changed(prev: EtaSnapshot | None, new: EtaSnapshot, now: datetime) -> bool:
    """Anti-jitter: show a new ETA only if it moved by more than 10 % of the time left or more
    than 5 minutes (or appeared/disappeared). Queue order changes are handled by the caller."""
    if prev is None:
        return True
    return _moved(prev.eta_first_listen, new.eta_first_listen, now) or _moved(
        prev.eta_done, new.eta_done, now
    )
