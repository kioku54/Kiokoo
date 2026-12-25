"""``/devices``: list and revoke the user's devices, register FCM push tokens."""

import uuid

from fastapi import APIRouter, status
from sqlalchemy import select, update

from app.api.deps import DbSession
from app.api.errors import error_responses, not_found
from app.api.schemas.devices import DeviceOut, PushTokenRequest
from app.auth import service
from app.auth.deps import CurrentDevice
from app.models import Device

router = APIRouter(prefix="/devices", tags=["devices"])


@router.get("", operation_id="devices_list", responses=error_responses(401))
async def list_devices(device: CurrentDevice, session: DbSession) -> list[DeviceOut]:
    """Active (not revoked) devices, most recently seen first."""
    rows = (
        await session.execute(
            select(Device)
            .where(Device.user_id == device.user_id, Device.revoked_at.is_(None))
            .order_by(Device.last_seen_at.desc().nulls_last(), Device.id)
        )
    ).scalars()
    return [
        DeviceOut(
            id=d.id,
            name=d.name,
            last_seen_at=d.last_seen_at,
            has_push_token=d.push_token is not None,
            is_current=d.id == device.id,
        )
        for d in rows
    ]


@router.delete(
    "/{device_id}",
    operation_id="devices_revoke",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404),
)
async def revoke_device(device_id: uuid.UUID, device: CurrentDevice, session: DbSession) -> None:
    """Revoke a device. Revoking the current device is the same as logging out."""
    if not await service.revoke_device(session, user_id=device.user_id, device_id=device_id):
        raise not_found("device not found")


@router.put(
    "/{device_id}/push-token",
    operation_id="devices_set_push_token",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404),
)
async def set_push_token(
    device_id: uuid.UUID, body: PushTokenRequest, device: CurrentDevice, session: DbSession
) -> None:
    """Set (or clear with null) the FCM token of one of the user's active devices.

    An FCM token belongs to one app install, so it is removed from any other device row.
    """
    target = await session.get(Device, device_id)
    if target is None or target.user_id != device.user_id or target.revoked_at is not None:
        raise not_found("device not found")
    if body.push_token is not None:
        await session.execute(
            update(Device)
            .where(Device.push_token == body.push_token, Device.id != device_id)
            .values(push_token=None)
        )
    target.push_token = body.push_token
