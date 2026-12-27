"""Admin CLI.

    python -m app.cli create-user --username me [--totp] [--force-reset-password]
    python -m app.cli seed-voices    # the default preset voice (ElevenLabs "Nhật Phong" or fake)

Kioku has exactly one account. ``create-user`` refuses when it already exists, unless
``--force-reset-password`` is given: then the password of that account is replaced and every
device is revoked (all apps must log in again). ``--totp`` (re)generates the TOTP secret and
prints it once.
"""

import argparse
import asyncio
import getpass
import sys
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import passwords, totp
from app.core.config import Settings, get_settings
from app.core.db import get_engine, get_sessionmaker, session_scope
from app.models import Device, User
from app.voices.service import seed_default_voice

MIN_PASSWORD_LENGTH = 12


class CliError(Exception):
    pass


@dataclass(frozen=True)
class UserCreated:
    username: str
    reset: bool
    totp_secret: str | None  # plain secret, only when --totp was given


async def create_user(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    username: str,
    password: str,
    enable_totp: bool,
    force_reset_password: bool,
    totp_key: str,
) -> UserCreated:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise CliError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    totp_secret = totp.generate_secret() if enable_totp else None

    async with session_scope(sessionmaker) as session:
        existing = (await session.execute(select(User).with_for_update())).scalars().all()
        if existing and not force_reset_password:
            raise CliError("a user already exists (single-account app); see --force-reset-password")
        if existing:
            user = next((u for u in existing if u.username == username), None)
            if user is None:
                raise CliError(f"no user named {username!r}")
            user.password_hash = passwords.hash_password(password)
            if totp_secret is not None:
                user.totp_secret = totp.encrypt_secret(totp_secret, totp_key)
            await session.execute(
                update(Device)
                .where(Device.user_id == user.id, Device.revoked_at.is_(None))
                .values(revoked_at=func.now(), push_token=None)
            )
        else:
            session.add(
                User(
                    username=username,
                    password_hash=passwords.hash_password(password),
                    totp_secret=totp.encrypt_secret(totp_secret, totp_key) if totp_secret else None,
                )
            )
    return UserCreated(username=username, reset=bool(existing), totp_secret=totp_secret)


def _prompt_password() -> str:
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        raise CliError("passwords do not match")
    return password


async def _run_create_user(args: argparse.Namespace) -> None:
    password = _prompt_password()
    try:
        result = await create_user(
            get_sessionmaker(),
            username=args.username,
            password=password,
            enable_totp=args.totp,
            force_reset_password=args.force_reset_password,
            totp_key=get_settings().totp_encryption_key.get_secret_value(),
        )
    finally:
        await get_engine().dispose()
    action = "password reset for" if result.reset else "created user"
    print(f"{action} {result.username!r}")
    if result.reset:
        print("all devices were revoked")
    if result.totp_secret:
        print("TOTP enabled. Add it to your authenticator app now; it is not shown again.")
        print(f"  secret: {result.totp_secret}")
        print(f"  uri:    {totp.provisioning_uri(result.totp_secret, result.username)}")


async def seed_voices(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings | None = None
) -> bool:
    """Create the default preset voice if missing ("Nhật Phong" on ElevenLabs when a key is
    configured, else the fake-engine voice). Returns whether it was created."""
    async with session_scope(sessionmaker) as session:
        return await seed_default_voice(session, settings or get_settings()) is not None


async def _run_seed_voices() -> None:
    try:
        created = await seed_voices(get_sessionmaker())
    finally:
        await get_engine().dispose()
    print("created the default preset voice" if created else "the default voice already exists")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-user", help="create the single account")
    create.add_argument("--username", required=True)
    create.add_argument("--totp", action="store_true", help="enable TOTP (prints the secret once)")
    create.add_argument(
        "--force-reset-password",
        action="store_true",
        help="reset the password of the existing account and revoke all devices",
    )
    sub.add_parser(
        "seed-voices",
        help='create the default preset voice if missing (ElevenLabs "Nhật Phong" when '
        "ELEVENLABS_API_KEY is set, else the fake engine)",
    )
    args = parser.parse_args(argv)

    try:
        if args.command == "create-user":
            asyncio.run(_run_create_user(args))
        elif args.command == "seed-voices":
            asyncio.run(_run_seed_voices())
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
