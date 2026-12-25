"""``/settings``: app-wide preferences stored in the ``settings`` table (G6)."""

from fastapi import APIRouter

from app.api.deps import DbSession
from app.api.errors import error_responses
from app.auth.deps import CurrentDevice
from app.core.settings_store import (
    NotificationPrefs,
    get_notification_prefs,
    put_notification_prefs,
)

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get(
    "/notifications",
    operation_id="settings_get_notifications",
    responses=error_responses(401),
)
async def get_notifications(device: CurrentDevice, session: DbSession) -> NotificationPrefs:
    """Notification preferences (defaults until first saved)."""
    return await get_notification_prefs(session)


@router.put(
    "/notifications",
    operation_id="settings_put_notifications",
    responses=error_responses(401, 422),
)
async def put_notifications(
    body: NotificationPrefs, device: CurrentDevice, session: DbSession
) -> NotificationPrefs:
    """Replace the notification preferences; returns the saved value."""
    await put_notification_prefs(session, body)
    return body
