"""Access tokens (JWT) and device-bound refresh tokens (G3).

Access token: HS256 JWT, claims ``sub`` (user id), ``did`` (device id), ``iat``, ``exp``,
``typ="access"``, ``jti``.

Refresh token: ``{device_id}.{random}.{mac}`` with ``random = secrets.token_urlsafe(32)`` and
``mac = HMAC-SHA256(jwt_secret, "refresh|{device_id}|{random}")`` (base64url). Only
``sha256(random)`` is stored (``devices.refresh_hash``); the device id prefix lets a reused
(rotated-out) token be traced back to its device so that device can be revoked (D-8).

The MAC proves the server issued that exact token for that device. Reuse detection revokes a
device only for a MAC-valid token: knowing a ``device_id`` alone (it appears in logs, in
access-token claims, in ``GET /devices``) is not enough to get the device revoked.

Legacy two-part tokens ``{device_id}.{random}`` (issued before the MAC was added) are still
accepted while they are the device's current token and are rotated into the new form; a stale
legacy token is refused without revoking anything, since it can't be told apart from a guess.
"""

import base64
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
_REFRESH_MAC_CONTEXT = b"kioku-refresh-v1"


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


@dataclass(frozen=True, slots=True)
class RefreshToken:
    device_id: uuid.UUID
    secret: str
    # True when the token carries a valid server MAC, i.e. the server issued it for this device.
    # False only for legacy two-part tokens (a present but wrong MAC is rejected by the parser).
    signed: bool


def _refresh_mac(device_id: uuid.UUID, secret: str, key: str) -> str:
    msg = b"|".join((_REFRESH_MAC_CONTEXT, str(device_id).encode(), secret.encode()))
    digest = hmac.new(key.encode(), msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def format_refresh_token(device_id: uuid.UUID, secret: str, *, key: str) -> str:
    return f"{device_id}.{secret}.{_refresh_mac(device_id, secret, key)}"


def parse_refresh_token(token: str, *, key: str) -> RefreshToken:
    """Split and authenticate a refresh token; strict about the format.

    Raises ``InvalidTokenError`` for anything malformed or carrying a wrong MAC.
    """
    parts = token.split(".")
    if len(parts) not in (2, 3):
        raise InvalidTokenError("malformed refresh token")
    device_part, secret = parts[0], parts[1]
    if not _SECRET_RE.fullmatch(secret):
        raise InvalidTokenError("malformed refresh token")
    try:
        device_id = uuid.UUID(device_part)
    except ValueError as exc:
        raise InvalidTokenError("malformed refresh token") from exc
    # Only the canonical form, so one device has exactly one token spelling.
    if str(device_id) != device_part:
        raise InvalidTokenError("malformed refresh token")
    if len(parts) == 2:
        return RefreshToken(device_id, secret, signed=False)
    if not hmac.compare_digest(parts[2], _refresh_mac(device_id, secret, key)):
        raise InvalidTokenError("bad refresh token signature")
    return RefreshToken(device_id, secret, signed=True)


def hash_refresh_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def refresh_secret_matches(secret: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_refresh_secret(secret), stored_hash)
