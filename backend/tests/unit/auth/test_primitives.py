"""Passwords, TOTP, access JWTs and refresh-token parsing."""

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from argon2 import PasswordHasher
from pyotp.totp import TOTP

from app.auth import passwords, tokens, totp

SECRET = "test-jwt-secret-at-least-32-bytes-long"


# ---- passwords --------------------------------------------------------------------------------


def test_password_roundtrip() -> None:
    h = passwords.hash_password("correct horse battery staple")
    assert h.startswith("$argon2id$")
    assert passwords.verify_password(h, "correct horse battery staple")
    assert not passwords.verify_password(h, "wrong")
    assert not passwords.needs_rehash(h)


def test_verify_garbage_hash_is_false() -> None:
    assert not passwords.verify_password("not-a-hash", "x")


def test_needs_rehash_for_weaker_params() -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("pw")
    assert passwords.verify_password(weak, "pw")
    assert passwords.needs_rehash(weak)


# ---- TOTP -------------------------------------------------------------------------------------


def test_totp_window() -> None:
    secret = totp.generate_secret()
    now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
    gen = TOTP(secret)
    assert totp.verify_totp(secret, gen.at(now), at=now)
    assert totp.verify_totp(secret, gen.at(now - timedelta(seconds=30)), at=now)
    assert totp.verify_totp(secret, gen.at(now + timedelta(seconds=30)), at=now)
    assert not totp.verify_totp(secret, gen.at(now - timedelta(seconds=90)), at=now)
    assert not totp.verify_totp(secret, gen.at(now + timedelta(seconds=90)), at=now)


def test_totp_match_step() -> None:
    secret = totp.generate_secret()
    now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
    gen = TOTP(secret)
    step = int(now.timestamp()) // 30
    assert totp.match_totp_step(secret, gen.at(now), at=now) == step
    assert totp.match_totp_step(secret, gen.at(now - timedelta(seconds=30)), at=now) == step - 1
    assert totp.match_totp_step(secret, gen.at(now + timedelta(seconds=30)), at=now) == step + 1
    assert totp.match_totp_step(secret, gen.at(now - timedelta(seconds=90)), at=now) is None


@pytest.mark.parametrize("code", ["", "12345", "1234567", "abcdef", "١٢٣٤٥٦"])
def test_totp_rejects_malformed_codes(code: str) -> None:
    assert not totp.verify_totp(totp.generate_secret(), code)


def test_totp_secret_encryption() -> None:
    secret = totp.generate_secret()
    stored = totp.encrypt_secret(secret, "key-1")
    assert secret not in stored
    assert totp.decrypt_secret(stored, "key-1") == secret
    with pytest.raises(totp.TotpKeyError):
        totp.decrypt_secret(stored, "key-2")


def test_provisioning_uri() -> None:
    uri = totp.provisioning_uri("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", "me")
    assert uri.startswith("otpauth://totp/Kioku:me?")
    assert "secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP" in uri


# ---- access tokens ----------------------------------------------------------------------------


def _access(now: datetime | None = None, ttl: timedelta = timedelta(minutes=15)) -> str:
    return tokens.create_access_token(
        user_id=uuid.UUID(int=1), device_id=uuid.UUID(int=2), secret=SECRET, ttl=ttl, now=now
    )


def test_access_token_roundtrip() -> None:
    claims = tokens.decode_access_token(_access(), secret=SECRET)
    assert claims.user_id == uuid.UUID(int=1)
    assert claims.device_id == uuid.UUID(int=2)
    assert claims.expires_at - claims.issued_at == timedelta(minutes=15)
    raw = jwt.decode(_access(), SECRET, algorithms=["HS256"])
    assert raw["typ"] == "access" and raw["jti"]


def test_access_token_expired() -> None:
    token = _access(now=datetime.now(UTC) - timedelta(minutes=16))
    with pytest.raises(tokens.InvalidTokenError):
        tokens.decode_access_token(token, secret=SECRET)


def test_access_token_wrong_secret() -> None:
    with pytest.raises(tokens.InvalidTokenError):
        tokens.decode_access_token(_access(), secret="another-secret-at-least-32-bytes-long")


def _forge(**overrides: object) -> str:
    now = int(datetime.now(UTC).timestamp())
    claims: dict[str, object] = {
        "sub": str(uuid.UUID(int=1)),
        "did": str(uuid.UUID(int=2)),
        "iat": now,
        "exp": now + 60,
        "typ": "access",
        "jti": "x",
    }
    claims.update(overrides)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, SECRET, "HS256")


@pytest.mark.parametrize(
    "overrides",
    [{"typ": "refresh"}, {"typ": None}, {"did": None}, {"sub": "not-a-uuid"}, {"jti": None}],
)
def test_access_token_bad_claims(overrides: dict[str, object]) -> None:
    with pytest.raises(tokens.InvalidTokenError):
        tokens.decode_access_token(_forge(**overrides), secret=SECRET)


def test_access_token_rejects_alg_none() -> None:
    token = jwt.encode({"sub": "x"}, key=None, algorithm="none")  # pyright: ignore[reportArgumentType]
    with pytest.raises(tokens.InvalidTokenError):
        tokens.decode_access_token(token, secret=SECRET)


# ---- refresh tokens ---------------------------------------------------------------------------


def test_refresh_token_roundtrip() -> None:
    device_id = uuid.uuid4()
    secret = tokens.new_refresh_secret()
    token = tokens.format_refresh_token(device_id, secret, key=SECRET)
    assert token.count(".") == 2
    assert tokens.parse_refresh_token(token, key=SECRET) == tokens.RefreshToken(
        device_id, secret, signed=True
    )
    stored = tokens.hash_refresh_secret(secret)
    assert len(stored) == 64 and secret not in stored
    assert tokens.refresh_secret_matches(secret, stored)
    assert not tokens.refresh_secret_matches(tokens.new_refresh_secret(), stored)


GOOD_ID = "0b6f2a39-6a1e-4c55-9a4e-2f7f1e3f9b10"
GOOD_SECRET = "A" * 43
GOOD_TOKEN = tokens.format_refresh_token(uuid.UUID(GOOD_ID), GOOD_SECRET, key=SECRET)
GOOD_MAC = GOOD_TOKEN.rsplit(".", 1)[1]


@pytest.mark.parametrize(
    "token",
    [
        "",
        ".",
        GOOD_ID,
        f"{GOOD_ID}.",
        f".{GOOD_SECRET}",
        f"not-a-uuid.{GOOD_SECRET}",
        f"{GOOD_ID.upper()}.{GOOD_SECRET}",  # non-canonical uuid spelling
        f"{GOOD_ID.replace('-', '')}.{GOOD_SECRET}",
        f"{GOOD_ID}.{GOOD_SECRET[:-1]}",
        f"{GOOD_ID}.{GOOD_SECRET}A",
        f"{GOOD_ID}.{GOOD_SECRET[:-1]}=",
        f"{GOOD_ID}.{GOOD_SECRET}.extra",
        f"{GOOD_ID}.{GOOD_SECRET}.",
        f"{GOOD_ID}.{GOOD_SECRET}.{GOOD_MAC}.x",
        f"{GOOD_ID}.{GOOD_SECRET[:-1]}é",
        f"{GOOD_ID}.{'B' * 43}.{GOOD_MAC}",  # MAC of another secret
        f"{uuid.uuid4()}.{GOOD_SECRET}.{GOOD_MAC}",  # MAC of another device
        tokens.format_refresh_token(uuid.UUID(GOOD_ID), GOOD_SECRET, key="other-key"),
    ],
)
def test_parse_refresh_token_malformed(token: str) -> None:
    with pytest.raises(tokens.InvalidTokenError):
        tokens.parse_refresh_token(token, key=SECRET)


def test_parse_refresh_token_good() -> None:
    assert tokens.parse_refresh_token(GOOD_TOKEN, key=SECRET) == tokens.RefreshToken(
        uuid.UUID(GOOD_ID), GOOD_SECRET, signed=True
    )


def test_parse_legacy_unsigned_refresh_token() -> None:
    assert tokens.parse_refresh_token(f"{GOOD_ID}.{GOOD_SECRET}", key=SECRET) == (
        tokens.RefreshToken(uuid.UUID(GOOD_ID), GOOD_SECRET, signed=False)
    )
