"""TOTP (RFC 6238, 30 s, 6 digits) with the secret encrypted at rest.

The stored value in ``users.totp_secret`` is a Fernet token. The Fernet key is derived from
the ``totp_encryption_key`` setting with SHA-256, so any high-entropy string works as the
setting value.
"""

import base64
import hashlib
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken
from pyotp import random_base32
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


def verify_totp(secret: str, code: str, *, at: datetime | None = None) -> bool:
    code = code.replace(" ", "")
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return False
    return TOTP(secret).verify(code, for_time=at, valid_window=VALID_WINDOW)


def _fernet(key: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def encrypt_secret(secret: str, key: str) -> str:
    return _fernet(key).encrypt(secret.encode()).decode()


def decrypt_secret(token: str, key: str) -> str:
    try:
        return _fernet(key).decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise TotpKeyError("stored TOTP secret can't be decrypted") from exc
