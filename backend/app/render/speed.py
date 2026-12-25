"""Measured assembly speed, for the ETA (architecture Part II §5).

Stored in ``settings`` under :data:`ASSEMBLE_SPEED_KEY` as
``{"s_per_audio_s": <EWMA of processing seconds per second of audio>, "samples": n}``.
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Setting

ASSEMBLE_SPEED_KEY = "assemble.speed"


@dataclass(frozen=True)
class AssembleSpeed:
    s_per_audio_s: float
    samples: int


async def get_assemble_speed(session: AsyncSession) -> AssembleSpeed | None:
    value = await session.scalar(select(Setting.value).where(Setting.key == ASSEMBLE_SPEED_KEY))
    if not value:
        return None
    return AssembleSpeed(float(value["s_per_audio_s"]), int(value["samples"]))


async def record_assemble_speed(
    session: AsyncSession, *, processing_s: float, audio_s: float, alpha: float
) -> AssembleSpeed | None:
    """Fold one measurement into the EWMA (in the caller's transaction). None if ``audio_s``
    is not positive (nothing to learn from)."""
    if audio_s <= 0:
        return None
    sample = processing_s / audio_s
    current = await session.scalar(
        select(Setting.value).where(Setting.key == ASSEMBLE_SPEED_KEY).with_for_update()
    )
    if current:
        prev = float(current["s_per_audio_s"])
        speed = AssembleSpeed(alpha * sample + (1 - alpha) * prev, int(current["samples"]) + 1)
    else:
        speed = AssembleSpeed(sample, 1)
    value = {"s_per_audio_s": speed.s_per_audio_s, "samples": speed.samples}
    await session.execute(
        insert(Setting)
        .values(key=ASSEMBLE_SPEED_KEY, value=value)
        .on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": value, "updated_at": func.now()}
        )
    )
    return speed
