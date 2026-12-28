"""``/auth``: login, refresh (rotation), logout. See docs/diagrams/08-auth.d2."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.api.deps import DbSession
from app.api.errors import error_responses, too_many_requests, unauthorized
from app.api.schemas.auth import LoginRequest, RefreshRequest, TokenPairResponse
from app.auth import service
from app.auth.deps import ClientIp, CurrentDevice
from app.auth.ratelimit import RateLimitedError
from app.core.config import Settings, get_settings

router = APIRouter(prefix="/auth", tags=["auth"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


def _response(pair: service.TokenPair) -> TokenPairResponse:
    return TokenPairResponse(
        device_id=pair.device_id,
        access_token=pair.access_token,
        expires_in=pair.access_expires_in,
        refresh_token=pair.refresh_token,
        refresh_expires_at=pair.refresh_expires_at,
    )


@router.post(
    "/login",
    operation_id="auth_login",
    responses=error_responses(401, 429),
)
async def login(
    body: LoginRequest, session: DbSession, settings: SettingsDep, ip: ClientIp
) -> TokenPairResponse:
    """Log in and register this device (or reuse it, when ``install_id`` matches one of the
    user's active devices). 401 on wrong username, password or TOTP code (one
    generic error); 429 when rate limited (``Retry-After`` header)."""
    try:
        pair = await service.login(
            session,
            settings,
            username=body.username,
            password=body.password,
            totp_code=body.totp,
            device_name=body.device_name,
            install_id=body.install_id,
            ip=ip,
        )
    except RateLimitedError as exc:
        raise too_many_requests(exc.retry_after_s) from None
    except service.AuthError as exc:
        raise unauthorized(exc.code) from None
    return _response(pair)


@router.post(
    "/refresh",
    operation_id="auth_refresh",
    responses=error_responses(401),
)
async def refresh(
    body: RefreshRequest, session: DbSession, settings: SettingsDep, ip: ClientIp
) -> TokenPairResponse:
    """Exchange the refresh token for a new pair. The old refresh token stops working; using
    it again revokes the device (the user must log in again)."""
    try:
        pair = await service.refresh(session, settings, token=body.refresh_token, ip=ip)
    except service.AuthError as exc:
        raise unauthorized(exc.code, "invalid or expired token") from None
    return _response(pair)


@router.post(
    "/logout",
    operation_id="auth_logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401),
)
async def logout(device: CurrentDevice, session: DbSession) -> None:
    """Revoke the current device (its refresh token stops working)."""
    await service.logout(session, device)
