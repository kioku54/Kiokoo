"""Accounts and devices (architecture §5) plus login rate limiting (G4)."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import UUID_PK_DEFAULT, Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_PK_DEFAULT)
    username: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]  # argon2id
    totp_secret: Mapped[str | None]
    # Last accepted TOTP time step (unix time // 30): codes are single-use, so a login must
    # present a code from a later step (replay protection).
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        # One active row per app installation: a re-login from the same install reuses it.
        Index(
            "uq_devices_user_id_install_id",
            "user_id",
            "install_id",
            unique=True,
            postgresql_where=text("install_id IS NOT NULL AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_PK_DEFAULT)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str | None]  # "Pixel 8", "iPad"
    # Client-generated id of the app installation (a UUID kept in app storage). Only ever
    # matched within the logged-in user's own devices, after the password/TOTP check.
    install_id: Mapped[str | None] = mapped_column(String(64))
    # G3: sha256 (hex) of the random part of the current refresh token `{device_id}.{random}`.
    refresh_hash: Mapped[str]
    refresh_expires_at: Mapped[datetime]
    push_token: Mapped[str | None]  # FCM token, refreshed on every app start
    last_seen_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class LoginAttempt(Base):
    """G4: shared login rate-limit counter (several uvicorn workers can't share RAM)."""

    __tablename__ = "login_attempts"
    __table_args__ = (Index(None, "ip", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Bound as str; psycopg returns IPv4Address/IPv6Address when loading.
    ip: Mapped[str] = mapped_column(INET)
    at: Mapped[datetime] = mapped_column(server_default=func.now())
    success: Mapped[bool]
