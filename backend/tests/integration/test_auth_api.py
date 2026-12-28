"""Auth and devices API against a real Postgres (diagram 08-auth)."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from pyotp.totp import TOTP
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.auth import ratelimit, tokens
from app.cli import CliError, create_user
from app.core.config import Settings, get_settings
from app.core.db import session_scope
from app.main import API_PREFIX, create_app
from app.models import Device, LoginAttempt, User

pytestmark = pytest.mark.integration

USERNAME = "me"
PASSWORD = "correct horse battery staple"
TOTP_KEY = "test-totp-key"
CLIENT_IP = "203.0.113.10"
OTHER_IP = "203.0.113.20"
CADDY_IP = "172.18.0.2"

type ClientFactory = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        jwt_secret="test-jwt-secret-at-least-32-bytes-long",  # pyright: ignore[reportArgumentType]
        totp_encryption_key=TOTP_KEY,  # pyright: ignore[reportArgumentType]
    )


@pytest.fixture
def app(db_sessionmaker: async_sessionmaker[AsyncSession], settings: Settings) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: db_sessionmaker
    app.dependency_overrides[get_settings] = lambda: settings
    return app


@pytest.fixture
def make_client(app: FastAPI) -> ClientFactory:
    @asynccontextmanager
    async def factory(peer: str = CLIENT_IP) -> AsyncIterator[httpx.AsyncClient]:
        transport = httpx.ASGITransport(app=app, client=(peer, 50000))
        async with httpx.AsyncClient(
            transport=transport, base_url=f"http://test{API_PREFIX}"
        ) as client:
            yield client

    return factory


@pytest.fixture
async def client(make_client: ClientFactory) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client() as c:
        yield c


async def _create_user(
    sm: async_sessionmaker[AsyncSession], *, enable_totp: bool = False
) -> str | None:
    result = await create_user(
        sm,
        username=USERNAME,
        password=PASSWORD,
        enable_totp=enable_totp,
        force_reset_password=False,
        totp_key=TOTP_KEY,
    )
    return result.totp_secret


@pytest.fixture
async def user(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    await _create_user(db_sessionmaker)


async def _login(
    client: httpx.AsyncClient, password: str = PASSWORD, **extra: object
) -> httpx.Response:
    return await client.post(
        "/auth/login", json={"username": USERNAME, "password": password, **extra}
    )


async def _login_ok(client: httpx.AsyncClient, name: str = "Pixel 8") -> dict[str, str]:
    resp = await _login(client, device_name=name)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _bearer(pair: dict[str, str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {pair['access_token']}"}


def _assert_error(resp: httpx.Response, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"]["code"] == code
    assert set(resp.json()["error"]) >= {"code", "message"}


# ---- login ------------------------------------------------------------------------------------


@pytest.mark.usefixtures("user")
async def test_login_ok(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    pair = await _login_ok(client)

    assert pair["token_type"] == "bearer"
    assert pair["expires_in"] == 15 * 60
    device_id = uuid.UUID(pair["device_id"])
    assert pair["refresh_token"].split(".")[0] == str(device_id)
    expires = datetime.fromisoformat(pair["refresh_expires_at"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=30))) < timedelta(minutes=1)

    async with session_scope(db_sessionmaker) as s:
        device = await s.get_one(Device, device_id)
        assert device.name == "Pixel 8"
        assert device.last_seen_at is not None
        # Only the hash of the random part is stored.
        assert pair["refresh_token"].split(".")[1] not in device.refresh_hash
        attempts = (await s.execute(select(LoginAttempt.ip, LoginAttempt.success))).all()
        # psycopg returns inet values as ipaddress objects.
        assert [(str(ip), ok) for ip, ok in attempts] == [(CLIENT_IP, True)]


@pytest.mark.usefixtures("user")
@pytest.mark.parametrize(
    "body",
    [
        {"username": USERNAME, "password": "wrong"},
        {"username": "nobody", "password": PASSWORD},
    ],
)
async def test_login_bad_credentials(client: httpx.AsyncClient, body: dict[str, str]) -> None:
    resp = await client.post("/auth/login", json=body)
    _assert_error(resp, 401, "invalid_credentials")
    assert resp.json()["error"]["message"] == "invalid credentials"


async def test_login_totp(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    secret = await _create_user(db_sessionmaker, enable_totp=True)
    assert secret is not None
    async with session_scope(db_sessionmaker) as s:
        stored = (await s.execute(select(User.totp_secret))).scalar_one()
        assert stored is not None and secret not in stored  # encrypted at rest

    _assert_error(await _login(client), 401, "invalid_credentials")
    _assert_error(await _login(client, totp="000000"), 401, "invalid_credentials")
    _assert_error(
        await _login(client, "wrong", totp=TOTP(secret).now()), 401, "invalid_credentials"
    )
    resp = await _login(client, totp=TOTP(secret).now())
    assert resp.status_code == 200, resp.text


async def test_validation_error_body(client: httpx.AsyncClient) -> None:
    # A malformed body is a 422 with the same envelope, without echoing the input.
    resp = await client.post("/auth/login", json={"password": "s3cret!"})
    _assert_error(resp, 422, "validation_error")
    assert "s3cret!" not in resp.text


# ---- protected routes -------------------------------------------------------------------------


@pytest.mark.usefixtures("user")
async def test_protected_route(client: httpx.AsyncClient, settings: Settings) -> None:
    resp = await client.get("/devices")
    _assert_error(resp, 401, "not_authenticated")
    assert resp.headers["www-authenticate"] == "Bearer"

    resp = await client.get("/devices", headers={"Authorization": "Bearer nope"})
    _assert_error(resp, 401, "invalid_token")

    pair = await _login_ok(client)
    resp = await client.get("/devices", headers=_bearer(pair))
    assert resp.status_code == 200
    assert resp.headers["x-request-id"]

    claims = tokens.decode_access_token(
        pair["access_token"], secret=settings.jwt_secret.get_secret_value()
    )
    expired = tokens.create_access_token(
        user_id=claims.user_id,
        device_id=claims.device_id,
        secret=settings.jwt_secret.get_secret_value(),
        ttl=timedelta(minutes=15),
        now=datetime.now(UTC) - timedelta(minutes=16),
    )
    resp = await client.get("/devices", headers={"Authorization": f"Bearer {expired}"})
    _assert_error(resp, 401, "invalid_token")
    assert resp.headers["www-authenticate"] == "Bearer"


@pytest.mark.usefixtures("user")
async def test_access_token_of_other_user_rejected(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    pair = await _login_ok(client)
    forged = tokens.create_access_token(
        user_id=uuid.uuid4(),  # device exists but belongs to someone else
        device_id=uuid.UUID(pair["device_id"]),
        secret=settings.jwt_secret.get_secret_value(),
        ttl=timedelta(minutes=15),
    )
    resp = await client.get("/devices", headers={"Authorization": f"Bearer {forged}"})
    _assert_error(resp, 401, "invalid_token")


async def test_request_id_is_echoed(client: httpx.AsyncClient) -> None:
    resp = await client.get("/devices", headers={"X-Request-ID": "abc-123"})
    assert resp.headers["x-request-id"] == "abc-123"


# ---- refresh ----------------------------------------------------------------------------------


@pytest.mark.usefixtures("user")
async def test_refresh_rotation_and_reuse_detection(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    first = await _login_ok(client)

    resp = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert resp.status_code == 200, resp.text
    second = resp.json()
    assert second["device_id"] == first["device_id"]
    assert second["refresh_token"] != first["refresh_token"]
    assert second["access_token"] != first["access_token"]
    assert (await client.get("/devices", headers=_bearer(second))).status_code == 200

    # The rotated-out token is reused: the device is revoked...
    resp = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    _assert_error(resp, 401, "invalid_token")
    async with session_scope(db_sessionmaker) as s:
        device = await s.get_one(Device, uuid.UUID(first["device_id"]))
        assert device.revoked_at is not None

    # ...so the legitimate new token and its access token stop working too.
    resp = await client.post("/auth/refresh", json={"refresh_token": second["refresh_token"]})
    _assert_error(resp, 401, "invalid_token")
    _assert_error(await client.get("/devices", headers=_bearer(second)), 401, "invalid_token")


@pytest.mark.usefixtures("user")
async def test_refresh_expired(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    pair = await _login_ok(client)
    async with session_scope(db_sessionmaker) as s:
        await s.execute(update(Device).values(refresh_expires_at=func.now() - timedelta(seconds=1)))

    resp = await client.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    _assert_error(resp, 401, "invalid_token")


@pytest.mark.usefixtures("user")
@pytest.mark.parametrize(
    "token",
    ["garbage", f"{uuid.uuid4()}.{'A' * 43}", f"{uuid.uuid4()}.short"],
)
async def test_refresh_malformed_or_unknown(client: httpx.AsyncClient, token: str) -> None:
    resp = await client.post("/auth/refresh", json={"refresh_token": token})
    _assert_error(resp, 401, "invalid_token")


# ---- logout and devices -----------------------------------------------------------------------


@pytest.mark.usefixtures("user")
async def test_logout_revokes(client: httpx.AsyncClient) -> None:
    pair = await _login_ok(client)

    resp = await client.post("/auth/logout", headers=_bearer(pair))
    assert resp.status_code == 204

    _assert_error(await client.get("/devices", headers=_bearer(pair)), 401, "invalid_token")
    resp = await client.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    _assert_error(resp, 401, "invalid_token")


@pytest.mark.usefixtures("user")
async def test_devices_list_and_revoke(client: httpx.AsyncClient) -> None:
    phone = await _login_ok(client, "Phone")
    tablet = await _login_ok(client, "Tablet")

    resp = await client.get("/devices", headers=_bearer(phone))
    assert resp.status_code == 200
    listed = {d["name"]: d for d in resp.json()}
    assert set(listed) == {"Phone", "Tablet"}
    assert listed["Phone"]["is_current"] and not listed["Tablet"]["is_current"]

    resp = await client.delete(f"/devices/{tablet['device_id']}", headers=_bearer(phone))
    assert resp.status_code == 204
    names = [d["name"] for d in (await client.get("/devices", headers=_bearer(phone))).json()]
    assert names == ["Phone"]

    resp = await client.post("/auth/refresh", json={"refresh_token": tablet["refresh_token"]})
    _assert_error(resp, 401, "invalid_token")
    # Already revoked / unknown.
    resp = await client.delete(f"/devices/{tablet['device_id']}", headers=_bearer(phone))
    _assert_error(resp, 404, "not_found")
    resp = await client.delete(f"/devices/{uuid.uuid4()}", headers=_bearer(phone))
    _assert_error(resp, 404, "not_found")


@pytest.mark.usefixtures("user")
async def test_push_token(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    phone = await _login_ok(client, "Phone")
    tablet = await _login_ok(client, "Tablet")

    async def put(target: dict[str, str], token: str | None) -> httpx.Response:
        return await client.put(
            f"/devices/{target['device_id']}/push-token",
            json={"push_token": token},
            headers=_bearer(phone),
        )

    async def stored() -> dict[str | None, str | None]:
        async with session_scope(db_sessionmaker) as s:
            return dict((await s.execute(select(Device.name, Device.push_token))).all())

    assert (await put(phone, "fcm-1")).status_code == 204
    # Any device of the (single) user, not only the caller's.
    assert (await put(tablet, "fcm-2")).status_code == 204
    assert await stored() == {"Phone": "fcm-1", "Tablet": "fcm-2"}

    # The same FCM token moves: it is cleared from the other device.
    assert (await put(tablet, "fcm-1")).status_code == 204
    assert await stored() == {"Phone": None, "Tablet": "fcm-1"}

    assert (await put(tablet, None)).status_code == 204
    assert await stored() == {"Phone": None, "Tablet": None}

    _assert_error(await put({"device_id": str(uuid.uuid4())}, "x"), 404, "not_found")
    await client.delete(f"/devices/{tablet['device_id']}", headers=_bearer(phone))
    _assert_error(await put(tablet, "x"), 404, "not_found")

    resp = await client.put(f"/devices/{phone['device_id']}/push-token", json={"push_token": "x"})
    _assert_error(resp, 401, "not_authenticated")


# ---- rate limiting (G4) -----------------------------------------------------------------------


@pytest.mark.usefixtures("user")
async def test_rate_limit(make_client: ClientFactory) -> None:
    async with make_client(CLIENT_IP) as attacker:
        for _ in range(5):
            _assert_error(await _login(attacker, "wrong"), 401, "invalid_credentials")
        # Blocked now, even with the right password.
        resp = await _login(attacker)
        _assert_error(resp, 429, "rate_limited")
        assert 0 < int(resp.headers["retry-after"]) <= 15 * 60

        # Spoofed X-Forwarded-For from an untrusted peer is ignored.
        resp = await attacker.post(
            "/auth/login",
            json={"username": USERNAME, "password": PASSWORD},
            headers={"X-Forwarded-For": OTHER_IP},
        )
        _assert_error(resp, 429, "rate_limited")

    async with make_client(OTHER_IP) as other:
        assert (await _login(other)).status_code == 200

    # Behind Caddy (trusted peer) the forwarded client IP is what counts.
    async with make_client(CADDY_IP) as caddy:
        resp = await caddy.post(
            "/auth/login",
            json={"username": USERNAME, "password": PASSWORD},
            headers={"X-Forwarded-For": CLIENT_IP},
        )
        _assert_error(resp, 429, "rate_limited")
        resp = await caddy.post(
            "/auth/login",
            json={"username": USERNAME, "password": PASSWORD},
            headers={"X-Forwarded-For": OTHER_IP},
        )
        assert resp.status_code == 200


@pytest.mark.usefixtures("user")
async def test_rate_limit_window(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    for _ in range(5):
        await _login(client, "wrong")
    # Age the failures: the oldest leaves the window first, so one more attempt is allowed.
    async with session_scope(db_sessionmaker) as s:
        await s.execute(text("UPDATE login_attempts SET at = at - interval '14 minutes 50 s'"))
        oldest = (await s.execute(select(func.min(LoginAttempt.id)))).scalar_one()
        await s.execute(
            update(LoginAttempt)
            .where(LoginAttempt.id == oldest)
            .values(at=func.now() - timedelta(minutes=16))
        )

    assert (await _login(client)).status_code == 200


async def test_prune_login_attempts(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(db_sessionmaker) as s:
        s.add_all(
            [
                LoginAttempt(ip="198.51.100.1", success=False, at=func.now() - timedelta(days=2)),
                LoginAttempt(ip="198.51.100.1", success=False),
            ]
        )
    async with session_scope(db_sessionmaker) as s:
        assert await ratelimit.prune_login_attempts(s) == 1
        assert (await s.execute(select(func.count()).select_from(LoginAttempt))).scalar_one() == 1


# ---- CLI --------------------------------------------------------------------------------------


@pytest.mark.usefixtures("user")
async def test_cli_single_account(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    pair = await _login_ok(client)

    with pytest.raises(CliError, match="already exists"):
        await _create_user(db_sessionmaker)
    with pytest.raises(CliError, match="no user named"):
        await create_user(
            db_sessionmaker,
            username="someone-else",
            password=PASSWORD,
            enable_totp=False,
            force_reset_password=True,
            totp_key=TOTP_KEY,
        )
    with pytest.raises(CliError, match="at least"):
        await create_user(
            db_sessionmaker,
            username=USERNAME,
            password="short",
            enable_totp=False,
            force_reset_password=True,
            totp_key=TOTP_KEY,
        )

    result = await create_user(
        db_sessionmaker,
        username=USERNAME,
        password="a brand new passphrase",
        enable_totp=False,
        force_reset_password=True,
        totp_key=TOTP_KEY,
    )
    assert result.reset

    # Every device was revoked; only the new password works.
    _assert_error(await client.get("/devices", headers=_bearer(pair)), 401, "invalid_token")
    _assert_error(await _login(client), 401, "invalid_credentials")
    assert (await _login(client, "a brand new passphrase")).status_code == 200


# ---- device reuse by install_id ---------------------------------------------------------------

INSTALL_ID = "3f2b8c1e-6a4d-4f7e-9c2a-1b5d8e7f0a12"


async def _device_rows(sm: async_sessionmaker[AsyncSession]) -> list[Device]:
    async with sm() as s:
        return list((await s.scalars(select(Device).order_by(Device.id))).all())


@pytest.mark.usefixtures("user")
async def test_login_with_install_id_reuses_the_device(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    resp = await _login(client, device_name="Pixel 8", install_id=INSTALL_ID)
    assert resp.status_code == 200, resp.text
    first = resp.json()
    first_seen = (await _device_rows(db_sessionmaker))[0].last_seen_at

    resp = await _login(client, device_name="Pixel 8 Pro", install_id=INSTALL_ID)
    assert resp.status_code == 200, resp.text
    second = resp.json()

    assert second["device_id"] == first["device_id"]
    rows = await _device_rows(db_sessionmaker)
    assert len(rows) == 1
    assert rows[0].install_id == INSTALL_ID
    assert rows[0].name == "Pixel 8 Pro"
    assert rows[0].last_seen_at is not None and first_seen is not None
    assert rows[0].last_seen_at >= first_seen
    # The refresh token family was rotated: the new pair works...
    assert (await client.get("/devices", headers=_bearer(second))).status_code == 200
    resp = await client.post("/auth/refresh", json={"refresh_token": second["refresh_token"]})
    assert resp.status_code == 200, resp.text
    # ...and the pre-login refresh token is stale: presenting it is reuse (device revoked).
    resp = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    _assert_error(resp, 401, "invalid_token")
    assert (await _device_rows(db_sessionmaker))[0].revoked_at is not None


@pytest.mark.usefixtures("user")
async def test_login_with_install_id_keeps_name_when_none_given(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    assert (await _login(client, device_name="Phone", install_id=INSTALL_ID)).status_code == 200
    assert (await _login(client, install_id=INSTALL_ID)).status_code == 200
    rows = await _device_rows(db_sessionmaker)
    assert [r.name for r in rows] == ["Phone"]


@pytest.mark.usefixtures("user")
async def test_login_install_id_after_revocation_creates_a_new_device(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    first = (await _login(client, install_id=INSTALL_ID)).json()
    assert (await client.post("/auth/logout", headers=_bearer(first))).status_code == 204

    second = (await _login(client, install_id=INSTALL_ID)).json()
    assert second["device_id"] != first["device_id"]
    # The revoked device stays revoked: its old tokens are still dead.
    _assert_error(await client.get("/devices", headers=_bearer(first)), 401, "invalid_token")
    assert (await client.get("/devices", headers=_bearer(second))).status_code == 200
    rows = await _device_rows(db_sessionmaker)
    assert len(rows) == 2
    assert {r.install_id for r in rows} == {INSTALL_ID}
    assert sum(r.revoked_at is None for r in rows) == 1


@pytest.mark.usefixtures("user")
async def test_login_without_install_id_always_adds_a_device(
    client: httpx.AsyncClient, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    a = await _login_ok(client)
    b = await _login_ok(client)
    assert a["device_id"] != b["device_id"]
    c = (await _login(client, install_id=INSTALL_ID)).json()
    assert c["device_id"] not in (a["device_id"], b["device_id"])
    assert len(await _device_rows(db_sessionmaker)) == 3


@pytest.mark.usefixtures("user")
@pytest.mark.parametrize(
    "install_id", ["", "short", "x" * 65, "has space-in-it", "../../etc/passwd", "ü" * 10]
)
async def test_login_install_id_is_validated(client: httpx.AsyncClient, install_id: str) -> None:
    _assert_error(await _login(client, install_id=install_id), 422, "validation_error")


@pytest.mark.usefixtures("user")
async def test_concurrent_logins_with_one_install_id_share_one_device(
    make_client: ClientFactory, db_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async def one(i: int) -> httpx.Response:
        async with make_client(f"198.51.100.{i + 1}") as c:  # distinct IPs: no shared IP lock
            return await _login(c, install_id=INSTALL_ID)

    results = await asyncio.gather(*(one(i) for i in range(5)))
    assert [r.status_code for r in results] == [200] * 5
    assert len({r.json()["device_id"] for r in results}) == 1
    assert len(await _device_rows(db_sessionmaker)) == 1
