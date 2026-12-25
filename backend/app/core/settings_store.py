"""Typed access to the app-wide ``settings`` key/value table (G6).

``get_json`` / ``put_json`` read and upsert one JSON value. Typed preferences are Pydantic
models stored under a fixed key; an unreadable stored value falls back to the defaults.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Setting

log = get_logger(__name__)

NOTIFICATIONS_KEY = "notifications"


async def get_json(session: AsyncSession, key: str, default: Any = None) -> Any:
    """The stored value of ``key``, or ``default`` when there is no row."""
    row = await session.scalar(select(Setting.value).where(Setting.key == key))
    return default if row is None else row


async def put_json(session: AsyncSession, key: str, value: Any) -> None:
    """Insert or replace the value of ``key``."""
    await session.execute(
        pg_insert(Setting)
        .values(key=key, value=value)
        .on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": value, "updated_at": func.now()}
        )
    )


type NotificationMode = Literal["milestones", "every_chapter", "off"]


class NotificationPrefs(BaseModel):
    """Visible push notifications. Data pushes (app state sync) are always sent."""

    model_config = ConfigDict(extra="forbid")

    mode: NotificationMode = Field(
        default="milestones",
        description=(
            "milestones: when chapter 1 and the whole book are ready; "
            "every_chapter: every finished chapter; off: no visible notification"
        ),
    )
    hide_titles: bool = Field(
        default=False,
        description="Replace book and chapter titles with generic text in notifications",
    )


async def get_notification_prefs(session: AsyncSession) -> NotificationPrefs:
    raw = await get_json(session, NOTIFICATIONS_KEY)
    if raw is None:
        return NotificationPrefs()
    try:
        return NotificationPrefs.model_validate(raw)
    except ValidationError:
        log.warning("settings.invalid_value", key=NOTIFICATIONS_KEY)
        return NotificationPrefs()


async def put_notification_prefs(session: AsyncSession, prefs: NotificationPrefs) -> None:
    await put_json(session, NOTIFICATIONS_KEY, prefs.model_dump(mode="json"))
