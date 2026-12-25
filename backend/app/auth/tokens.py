"""Access tokens (JWT) and device-bound refresh tokens (G3).

Access token: HS256 JWT, claims ``sub`` (user id), ``did`` (device id), ``iat``, ``exp``,
``typ="access"``, ``jti``.

Refresh token: ``{device_id}.{secrets.token_urlsafe(32)}``. Only ``sha256(random part)`` is
stored (``devices.refresh_hash``); the device id prefix lets a reused (rotated-out) token be
traced back to its device so that device can be revoked (D-8).
"""

import hashlib
import hmac
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

ALGORITHM = "HS256"
ACCESS_TYPE = "access"
_REQUIRED_CLAIMS = ["sub", "did", "iat", "exp", "typ", "jti"]
# token_urlsafe(32) → 43 base64url characters.
_SECRET_RE = re.compile(r"[A-Za-z0-9_-]{43}")


class InvalidTokenError(Exception):
    """Malformed, expired or otherwise unacceptable token. Never carries the token itself."""


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: uuid.UUID
    device_id: uuid.UUID
    issued_at: datetime
    expires_at: datetime
    jti: str


def create_access_token(
    *,
    user_id: uuid.UUID,
    device_id: uuid.UUID,
    secret: str,
    ttl: timedelta,
    now: datetime | None = None,
) -> str:
    now = now or datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "did": str(device_id),
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
        "typ": ACCESS_TYPE,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, secret, algorithm=ALGORITHM)


def decode_access_token(token: str, *, secret: str) -> AccessClaims:
    try:
        claims = jwt.decode(
            token, secret, algorithms=[ALGORITHM], options={"require": _REQUIRED_CLAIMS}
        )
        if claims["typ"] != ACCESS_TYPE:
            raise InvalidTokenError("wrong token type")
        return AccessClaims(
            user_id=uuid.UUID(claims["sub"]),
            device_id=uuid.UUID(claims["did"]),
            issued_at=datetime.fromtimestamp(claims["iat"], UTC),
            expires_at=datetime.fromtimestamp(claims["exp"], UTC),
            jti=str(claims["jti"]),
        )
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise InvalidTokenError("invalid access token") from exc


def new_refresh_secret() -> str:
    return secrets.token_urlsafe(32)


def format_refresh_token(device_id: uuid.UUID, secret: str) -> str:
    return f"{device_id}.{secret}"


def parse_refresh_token(token: str) -> tuple[uuid.UUID, str]:
    """Split a refresh token into (device id, random part); strict about the format."""
    device_part, sep, secret = token.partition(".")
    if not sep or not _SECRET_RE.fullmatch(secret):
        raise InvalidTokenError("malformed refresh token")
    try:
        device_id = uuid.UUID(device_part)
    except ValueError as exc:
        raise InvalidTokenError("malformed refresh token") from exc
    # Only the canonical form, so one device has exactly one token spelling.
    if str(device_id) != device_part:
        raise InvalidTokenError("malformed refresh token")
    return device_id, secret


def hash_refresh_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def refresh_secret_matches(secret: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_refresh_secret(secret), stored_hash)
