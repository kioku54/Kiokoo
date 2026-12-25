"""ETA accuracy (G5, architecture Part II §5): predicted vs actual chapter time -> p10-p90.

* When the dispatcher first claims a chapter (:func:`mark_synth_started`, in its claim
  transaction), ``chapter_audio.synth_started_at`` and ``eta_predicted_at`` (when we expect
  the chapter to be playable, synthesis + assembly) are stamped, unless already set.
* When the assembler commits the chapter ``done`` (:func:`record_chapter_finished`), one
  ``eta_samples`` row is written and both columns are cleared (a re-render stamps them again).
* :func:`eta_range` turns the last :data:`MAX_SAMPLES` samples into p10/p90 multipliers of the
  remaining time; with fewer than :data:`MIN_SAMPLES` the estimate is labelled rough.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.eta.estimate import assemble_seconds, synth_seconds
from app.eta.inputs import load_params
from app.models import ChapterAudio, EtaSample
from app.render.plan import ChapterPlan

MAX_SAMPLES = 50
MIN_SAMPLES = 3
# Multipliers shown while the estimate is rough (fewer than MIN_SAMPLES samples).
ROUGH_RANGE = (0.75, 1.5)


@dataclass(frozen=True)
class EtaRange:
    """Multipliers of the remaining time: [remaining * p10, remaining * p90]."""

    p10: float
    p90: float
    samples: int
    rough: bool


def _pk(
    render_id: uuid.UUID, chapter_id: uuid.UUID
) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return (ChapterAudio.render_id == render_id, ChapterAudio.chapter_id == chapter_id)


async def mark_synth_started(session: AsyncSession, settings: Settings, plan: ChapterPlan) -> None:
    """Stamp the start and the predicted ready time of ``plan``'s chapter, once per render of
    the chapter (no-op if already stamped). Runs in the caller's transaction."""
    stamped = await session.scalar(
        select(ChapterAudio.synth_started_at).where(*_pk(plan.render_id, plan.chapter_id))
    )
    if stamped is not None:
        return
    now = await session.scalar(select(func.now()))
    assert now is not None
    params = await load_params(session, settings, now)
    predicted_s = synth_seconds(
        params, plan.engine, plan.voice_key, plan.total_chars
    ) + assemble_seconds(params, plan.total_chars)
    if params.endpoint_idle:
        predicted_s += params.cold_start_s
    await session.execute(
        update(ChapterAudio)
        .where(*_pk(plan.render_id, plan.chapter_id), ChapterAudio.synth_started_at.is_(None))
        .values(synth_started_at=now, eta_predicted_at=now + timedelta(seconds=predicted_s))
        .execution_options(synchronize_session=False)
    )


async def record_chapter_finished(
    session: AsyncSession, render_id: uuid.UUID, chapter_id: uuid.UUID
) -> EtaSample | None:
    """Turn the stamps of a chapter that just became ``done`` into a sample; clear them."""
    row = (
        await session.execute(
            select(ChapterAudio.synth_started_at, ChapterAudio.eta_predicted_at, func.now()).where(
                *_pk(render_id, chapter_id)
            )
        )
    ).one_or_none()
    if row is None:
        return None
    started, predicted_at, now = row
    if started is None or predicted_at is None:
        return None
    await session.execute(
        update(ChapterAudio)
        .where(*_pk(render_id, chapter_id))
        .values(synth_started_at=None, eta_predicted_at=None)
        .execution_options(synchronize_session=False)
    )
    return await record_eta_sample(
        session,
        render_id,
        chapter_id,
        predicted_s=(predicted_at - started).total_seconds(),
        actual_s=(now - started).total_seconds(),
    )


async def record_eta_sample(
    session: AsyncSession,
    render_id: uuid.UUID,
    chapter_id: uuid.UUID,
    predicted_s: float,
    actual_s: float,
) -> EtaSample | None:
    """Store one sample and keep only the newest :data:`MAX_SAMPLES`."""
    if predicted_s <= 0 or actual_s < 0:
        return None
    sample = EtaSample(
        render_id=render_id, chapter_id=chapter_id, predicted_s=predicted_s, actual_s=actual_s
    )
    session.add(sample)
    await session.flush()
    newest = select(EtaSample.id).order_by(EtaSample.id.desc()).limit(MAX_SAMPLES)
    await session.execute(
        delete(EtaSample)
        .where(EtaSample.id.not_in(newest.scalar_subquery()))
        .execution_options(synchronize_session=False)
    )
    return sample


def percentile(values: list[float], q: float) -> float:
    """Linear-interpolated percentile (0 <= q <= 1) of a non-empty list."""
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def range_from_samples(samples: list[tuple[float, float]]) -> EtaRange:
    """``(predicted_s, actual_s)`` pairs -> p10/p90 of ``actual / predicted``."""
    ratios = [actual / predicted for predicted, actual in samples if predicted > 0]
    if len(ratios) < MIN_SAMPLES:
        return EtaRange(ROUGH_RANGE[0], ROUGH_RANGE[1], len(ratios), rough=True)
    return EtaRange(percentile(ratios, 0.1), percentile(ratios, 0.9), len(ratios), rough=False)


async def eta_range(session: AsyncSession) -> EtaRange:
    rows = await session.execute(
        select(EtaSample.predicted_s, EtaSample.actual_s)
        .order_by(EtaSample.id.desc())
        .limit(MAX_SAMPLES)
    )
    return range_from_samples([(float(p), float(a)) for p, a in rows])
