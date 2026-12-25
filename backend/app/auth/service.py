"""Login, refresh-token rotation with reuse detection (D-8, G3), logout and device revocation.

Functions take the request's session. Where a failure must be persisted even though the
request ends in an error (a failed login attempt, a device revoked on token reuse) they
commit before raising; the request-level rollback then has nothing left to undo.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import passwords, ratelimit, tokens, totp
from app.core.config import Settings
from app.core.logging import get_logger
from app.models import Device, User

log = get_logger(__name__)


class AuthError(Exception):
    """Authentication failed. ``code`` is safe to show; the message stays generic."""

    def __init__(self, code: str = "invalid_credentials") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class TokenPair:
    device_id: uuid.UUID
    access_token: str
    access_expires_in: int  # seconds
    refresh_token: str
    refresh_expires_at: datetime


def _issue(settings: Settings, device: Device, refresh_secret: str, now: datetime) -> TokenPair:
    ttl = timedelta(seconds=settings.access_token_ttl_s)
    return TokenPair(
        device_id=device.id,
        access_token=tokens.create_access_token(
            user_id=device.user_id,
            device_id=device.id,
            secret=settings.jwt_secret.get_secret_value(),
            ttl=ttl,
            now=now,
        ),
        access_expires_in=settings.access_token_ttl_s,
        refresh_token=tokens.format_refresh_token(device.id, refresh_secret),
        refresh_expires_at=device.refresh_expires_at,
    )


def _rotate(settings: Settings, device: Device, now: datetime) -> str:
    """Give ``device`` a fresh refresh secret; returns the secret (only the hash is stored)."""
    secret = tokens.new_refresh_secret()
    device.refresh_hash = tokens.hash_refresh_secret(secret)
    device.refresh_expires_at = now + timedelta(days=settings.refresh_token_ttl_days)
    device.last_seen_at = now
    return secret


def _credentials_ok(settings: Settings, user: User | None, password: str, code: str | None) -> bool:
    if user is None:
        passwords.burn_verify()
        return False
    if not passwords.verify_password(user.password_hash, password):
        return False
    if user.totp_secret is None:
        return True
    secret = totp.decrypt_secret(user.totp_secret, settings.totp_encryption_key.get_secret_value())
    return code is not None and totp.verify_totp(secret, code)


async def login(
    session: AsyncSession,
    settings: Settings,
    *,
    username: str,
    password: str,
    totp_code: str | None,
    device_name: str | None,
    ip: str,
) -> TokenPair:
    """Check credentials and register a new device. Raises ``RateLimitedError``/``AuthError``."""
    key = ratelimit.bucket(ip)  # per address; per /64 for IPv6
    await ratelimit.lock_ip(session, key)
    await ratelimit.check_login_allowed(
        session,
        key,
        max_failures=settings.login_max_failures,
        window=timedelta(seconds=settings.login_window_s),
    )

    user = (
        await session.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()
    if not _credentials_ok(settings, user, password, totp_code):
        await ratelimit.record_attempt(session, key, success=False)
        await session.commit()
        log.info("login_failed", ip=ip)
        raise AuthError()
    assert user is not None

    await ratelimit.record_attempt(session, key, success=True)
    if passwords.needs_rehash(user.password_hash):
        user.password_hash = passwords.hash_password(password)

    now = datetime.now(UTC)
    device = Device(id=uuid.uuid4(), user_id=user.id, name=device_name)
    secret = _rotate(settings, device, now)
    session.add(device)
    await session.flush()
    log.info("login_succeeded", ip=ip, device_id=str(device.id))
    return _issue(settings, device, secret, now)


async def refresh(session: AsyncSession, settings: Settings, *, token: str, ip: str) -> TokenPair:
    """Rotate the device's refresh token. A stale token revokes the device (reuse detection)."""
    try:
        device_id, secret = tokens.parse_refresh_token(token)
    except tokens.InvalidTokenError as exc:
        raise AuthError("invalid_token") from exc

    # Row lock: concurrent refreshes of one device are serialised, so rotation is atomic.
    device = (
        await session.execute(select(Device).where(Device.id == device_id).with_for_update())
    ).scalar_one_or_none()
    if device is None or device.revoked_at is not None:
        raise AuthError("invalid_token")

    if not tokens.refresh_secret_matches(secret, device.refresh_hash):
        device.revoked_at = func.now()
        device.push_token = None
        await session.commit()
        log.warning("refresh_token_reuse_detected", device_id=str(device_id), ip=ip)
        raise AuthError("invalid_token")

    now = datetime.now(UTC)
    if device.refresh_expires_at <= now:
        raise AuthError("invalid_token")

    new_secret = _rotate(settings, device, now)
    await session.flush()
    return _issue(settings, device, new_secret, now)


async def revoke_device(session: AsyncSession, *, user_id: uuid.UUID, device_id: uuid.UUID) -> bool:
    """Revoke one of the user's active devices; False when there is no such device."""
    result = await session.execute(
        update(Device)
        .where(Device.id == device_id, Device.user_id == user_id, Device.revoked_at.is_(None))
        .values(revoked_at=func.now(), push_token=None)
    )
    return result.rowcount > 0  # pyright: ignore[reportAttributeAccessIssue]


async def logout(session: AsyncSession, device: Device) -> None:
    await revoke_device(session, user_id=device.user_id, device_id=device.id)
