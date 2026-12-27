"""TOTP (RFC 6238, 30 s, 6 digits) with the secret encrypted at rest.

The stored value in ``users.totp_secret`` is a Fernet token. The Fernet key is derived from
the ``totp_encryption_key`` setting with SHA-256, so any high-entropy string works as the
setting value.
"""

import base64
import hashlib
import time
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken
from pyotp import random_base32, utils
from pyotp.totp import TOTP

ISSUER = "Kioku"
# Accept the previous and the next 30 s step too (clock drift, slow typing).
VALID_WINDOW = 1


class TotpKeyError(Exception):
    """The stored TOTP secret can't be decrypted with the configured key."""


def generate_secret() -> str:
    return random_base32()


def provisioning_uri(secret: str, username: str) -> str:
    return TOTP(secret).provisioning_uri(name=username, issuer_name=ISSUER)


def match_totp_step(secret: str, code: str, *, at: datetime | None = None) -> int | None:
    """The 30 s time step ``code`` belongs to (within ``VALID_WINDOW``), or None if invalid.

    Callers make codes single-use by remembering the last accepted step per user
    (``users.totp_last_step``) and refusing any step at or before it.
    """
    code = code.replace(" ", "")
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    gen = TOTP(secret)
    current = gen.timecode(at if at is not None else time.time())
    for step in range(current - VALID_WINDOW, current + VALID_WINDOW + 1):
        if utils.strings_equal(code, gen.generate_otp(step)):
            return step
    return None


def verify_totp(secret: str, code: str, *, at: datetime | None = None) -> bool:
    """Stateless check (no replay protection); see ``match_totp_step``."""
    return match_totp_step(secret, code, at=at) is not None


def _fernet(key: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def encrypt_secret(secret: str, key: str) -> str:
    return _fernet(key).encrypt(secret.encode()).decode()


def decrypt_secret(token: str, key: str) -> str:
    try:
        return _fernet(key).decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise TotpKeyError("stored TOTP secret can't be decrypted") from exc
