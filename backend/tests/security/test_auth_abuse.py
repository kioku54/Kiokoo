"""Authentication abuse against the real app (Postgres + MinIO via testcontainers).

Forged/expired/confused JWTs, revoked devices, refresh-token reuse and races, login
rate-limit bypass attempts (spoofed X-Forwarded-For, IPv6 address rotation), TOTP brute
force, and a loose timing check on unknown usernames.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import statistics
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from fastapi import FastAPI
from pyotp.totp import TOTP
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.passwords import hash_password
from app.auth.ratelimit import bucket
from app.auth.tokens import create_access_token
from app.cli import create_user
from app.core.config import Settings
from app.main import API_PREFIX
from app.models import Device, User
from tests.integration.api.conftest import PASSWORD, TOTP_KEY, USERNAME

pytestmark = [pytest.mark.integration, pytest.mark.security]

SM = async_sessionmaker[AsyncSession]
UNTRUSTED_PEER = "203.0.113.10"  # the ``anon`` client's address


@asynccontextmanager
async def client_from(app: FastAPI, host: str) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=(host, 50000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}") as c:
        yield c


async def login(c: httpx.AsyncClient, **extra: str) -> httpx.Response:
    return await c.post("/auth/login", json={"username": USERNAME, "password": PASSWORD, **extra})


async def make_user(sm: SM, *, enable_totp: bool = False) -> str | None:
    result = await create_user(
        sm,
        username=USERNAME,
        password=PASSWORD,
        enable_totp=enable_totp,
        force_reset_password=False,
        totp_key=TOTP_KEY,
    )
    return result.totp_secret


def b64(data: dict[str, object] | bytes) -> str:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def claims_of(token: str) -> dict[str, object]:
    return jwt.decode(token, options={"verify_signature": False})


# ---- Access tokens ---------------------------------------------------------------------------


def _forgeries(token: str, secret: str) -> dict[str, str]:
    claims = claims_of(token)
    now = datetime.now(UTC)
    header, payload, signature = token.split(".")
    return {
        "alg-none": f"{b64({'alg': 'none', 'typ': 'JWT'})}.{payload}.",
        "alg-none-upper": f"{b64({'alg': 'NONE', 'typ': 'JWT'})}.{payload}.",
        "alg-hs512-same-secret": jwt.encode(claims, secret, algorithm="HS512"),
        "wrong-secret": jwt.encode(claims, "x" * 40, algorithm="HS256"),
        "empty-secret": f"{header}.{payload}."
        + b64(hmac.new(b"", f"{header}.{payload}".encode(), hashlib.sha256).digest()),
        "tampered-payload": f"{header}.{b64({**claims, 'did': str(uuid.uuid4())})}.{signature}",
        "signature-stripped": f"{header}.{payload}.",
        "expired": jwt.encode(
            {
                **claims,
                "iat": int((now - timedelta(hours=2)).timestamp()),
                "exp": int((now - timedelta(hours=1)).timestamp()),
            },
            secret,
            algorithm="HS256",
        ),
        "typ-refresh": jwt.encode({**claims, "typ": "refresh"}, secret, algorithm="HS256"),
        "typ-missing": jwt.encode(
            {k: v for k, v in claims.items() if k != "typ"}, secret, algorithm="HS256"
        ),
        "exp-missing": jwt.encode(
            {k: v for k, v in claims.items() if k != "exp"}, secret, algorithm="HS256"
        ),
        "unknown-device": jwt.encode({**claims, "did": str(uuid.uuid4())}, secret, "HS256"),
        "other-user": jwt.encode({**claims, "sub": str(uuid.uuid4())}, secret, "HS256"),
        "did-not-uuid": jwt.encode({**claims, "did": "' OR 1=1 --"}, secret, "HS256"),
        "garbage": "not.a.jwt",
        "huge": "a" * 100_000,
    }


async def test_forged_and_confused_access_tokens_are_rejected(
    anon: httpx.AsyncClient, db_sessionmaker: SM, settings: Settings
) -> None:
    await make_user(db_sessionmaker)
    resp = await login(anon)
    token = resp.json()["access_token"]
    refresh_token = resp.json()["refresh_token"]
    forgeries = _forgeries(token, settings.jwt_secret.get_secret_value())
    forgeries["refresh-token-as-access"] = refresh_token

    ok = await anon.get("/books", headers={"Authorization": f"Bearer {token}"})
    assert ok.status_code == 200
    for name, forged in forgeries.items():
        for header in (f"Bearer {forged}", f"bearer {forged}", forged):
            resp = await anon.get("/books", headers={"Authorization": header})
            assert resp.status_code == 401, (name, header[:30], resp.text)
            assert "Traceback" not in resp.text
    # Tokens are not accepted from other places either.
    resp = await anon.get(f"/books?access_token={token}")
    assert resp.status_code == 401
    resp = await anon.get("/books", cookies={"access_token": token})
    assert resp.status_code == 401


async def test_revoked_device_token_stops_working_immediately(
    client: httpx.AsyncClient, db_sessionmaker: SM
) -> None:
    assert (await client.get("/books")).status_code == 200
    assert (await client.post("/auth/logout")).status_code == 204
    resp = await client.get("/books")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_token"


async def test_valid_token_signed_with_the_secret_needs_an_active_device(
    client: httpx.AsyncClient, db_sessionmaker: SM, settings: Settings
) -> None:
    """Even a correctly signed token is refused once its device row is revoked or gone."""
    claims = claims_of(client.headers["Authorization"].removeprefix("Bearer "))
    async with db_sessionmaker() as s:
        user_id = await s.scalar(select(User.id))
    assert user_id is not None
    token = create_access_token(
        user_id=user_id,
        device_id=uuid.UUID(str(claims["did"])),
        secret=settings.jwt_secret.get_secret_value(),
        ttl=timedelta(minutes=5),
    )
    assert (await client.get("/books", headers={"Authorization": f"Bearer {token}"})).is_success
    async with db_sessionmaker() as s, s.begin():
        device = await s.get(Device, uuid.UUID(str(claims["did"])))
        assert device is not None
        device.revoked_at = datetime.now(UTC)
    resp = await client.get("/books", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def _protected_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every operation of the OpenAPI schema except login and refresh, with random ids."""
    public = {f"{API_PREFIX}/auth/login", f"{API_PREFIX}/auth/refresh"}
    routes: list[tuple[str, str]] = []
    for path, operations in app.openapi()["paths"].items():
        if path in public:
            continue
        concrete = re.sub(r"\{[^}]+\}", lambda _: str(uuid.uuid4()), path)
        routes.extend((method.upper(), concrete) for method in operations)
    return routes


async def test_every_api_route_requires_a_token(app: FastAPI, anon: httpx.AsyncClient) -> None:
    routes = _protected_routes(app)
    assert len(routes) > 30
    transport = httpx.ASGITransport(app=app, client=(UNTRUSTED_PEER, 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        for method, path in routes:
            for headers in ({}, {"Authorization": "Bearer garbage"}):
                resp = await c.request(method, path, json={}, headers=headers)
                assert resp.status_code == 401, (method, path, resp.status_code, resp.text)


# ---- SSE -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic bWU6cGFzcw=="}],
    ids=["no-token", "bad-token", "basic-auth"],
)
async def test_sse_requires_a_valid_token(anon: httpx.AsyncClient, headers: dict[str, str]) -> None:
    resp = await anon.get("/events", headers=headers)
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/json")


async def test_sse_does_not_accept_a_token_in_the_query_string(
    client: httpx.AsyncClient,
) -> None:
    token = client.headers.pop("Authorization").removeprefix("Bearer ")
    resp = await client.get(f"/events?token={token}&access_token={token}")
    assert resp.status_code == 401


# ---- Refresh tokens --------------------------------------------------------------------------


async def test_refresh_token_reuse_revokes_the_device(
    anon: httpx.AsyncClient, db_sessionmaker: SM
) -> None:
    await make_user(db_sessionmaker)
    first = (await login(anon)).json()
    rotated = await anon.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert rotated.status_code == 200
    new = rotated.json()

    reuse = await anon.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert reuse.status_code == 401
    # Reuse detection revoked the device: the legitimately rotated pair is dead too.
    again = await anon.post("/auth/refresh", json={"refresh_token": new["refresh_token"]})
    assert again.status_code == 401
    me = await anon.get("/books", headers={"Authorization": f"Bearer {new['access_token']}"})
    assert me.status_code == 401


async def test_concurrent_refreshes_with_one_token_issue_at_most_one_pair(
    anon: httpx.AsyncClient, db_sessionmaker: SM
) -> None:
    await make_user(db_sessionmaker)
    token = (await login(anon)).json()["refresh_token"]
    results = await asyncio.gather(
        *(anon.post("/auth/refresh", json={"refresh_token": token}) for _ in range(8))
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses.count(200) <= 1, statuses
    assert set(statuses) <= {200, 401}, statuses
    # The losers presented a rotated-out token: that is reuse, so the device is revoked and the
    # winner's new token does not work either (fail closed).
    winners = [r.json() for r in results if r.status_code == 200]
    if winners and statuses.count(401):
        resp = await anon.post("/auth/refresh", json={"refresh_token": winners[0]["refresh_token"]})
        assert resp.status_code == 401


async def test_known_device_id_alone_cannot_get_the_device_revoked(
    anon: httpx.AsyncClient, db_sessionmaker: SM
) -> None:
    """Reuse detection needs a genuine (server-MAC'd) token of the device, not just its id."""
    await make_user(db_sessionmaker)
    pair = (await login(anon)).json()
    device_id, _secret, mac = pair["refresh_token"].split(".")
    forged = [
        f"{device_id}.{'A' * 43}",  # legacy (unsigned) form
        f"{device_id}.{'A' * 43}.{'A' * 43}",
        f"{device_id}.{'A' * 43}.{mac}",  # MAC of another secret
    ]
    for token in forged:
        resp = await anon.post("/auth/refresh", json={"refresh_token": token})
        assert resp.status_code == 401
    async with db_sessionmaker() as s:
        device = await s.get(Device, uuid.UUID(device_id))
        assert device is not None and device.revoked_at is None
    # The device's real token still works.
    resp = await anon.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    assert resp.status_code == 200


async def test_stale_legacy_unsigned_token_is_refused_without_revoking(
    anon: httpx.AsyncClient, db_sessionmaker: SM
) -> None:
    """Pre-MAC tokens still work while current, but a stale one can't be told from a guess."""
    await make_user(db_sessionmaker)
    pair = (await login(anon)).json()
    legacy = pair["refresh_token"].rsplit(".", 1)[0]
    rotated = await anon.post("/auth/refresh", json={"refresh_token": legacy})
    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"].count(".") == 2  # upgraded to the signed form
    resp = await anon.post("/auth/refresh", json={"refresh_token": legacy})
    assert resp.status_code == 401
    new = await anon.post("/auth/refresh", json={"refresh_token": rotated.json()["refresh_token"]})
    assert new.status_code == 200


@pytest.mark.parametrize(
    "mangle",
    [
        lambda t: t + "A",
        lambda t: t.upper(),
        lambda t: t.split(".")[0] + ".",
        lambda t: "." + t.split(".")[1],
        lambda t: t.split(".")[0].replace("-", "") + "." + t.split(".")[1],
        lambda t: f"{uuid.uuid4()}.{t.split('.')[1]}",
        lambda t: t.split(".")[1],
        lambda t: "x" * 256,
        lambda t: t.split(".")[0] + ".' OR '1'='1",
    ],
)
async def test_malformed_refresh_tokens_are_rejected(
    anon: httpx.AsyncClient, db_sessionmaker: SM, mangle: Callable[[str], str]
) -> None:
    await make_user(db_sessionmaker)
    token = (await login(anon)).json()["refresh_token"]
    resp = await anon.post("/auth/refresh", json={"refresh_token": mangle(token)})
    assert resp.status_code in (401, 422), resp.text


# ---- Login rate limiting ---------------------------------------------------------------------


async def test_spoofed_forwarded_headers_from_untrusted_peer_do_not_reset_the_limit(
    anon: httpx.AsyncClient, db_sessionmaker: SM, settings: Settings
) -> None:
    await make_user(db_sessionmaker)
    for i in range(settings.login_max_failures):
        resp = await anon.post(
            "/auth/login",
            json={"username": USERNAME, "password": "wrong"},
            headers={
                "X-Forwarded-For": f"198.51.100.{i}",
                "X-Real-IP": f"198.51.100.{i}",
                "Forwarded": f"for=198.51.100.{i}",
            },
        )
        assert resp.status_code == 401
    resp = await anon.post(
        "/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        headers={"X-Forwarded-For": "198.51.100.200"},
    )
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) > 0


async def test_rate_limit_blocks_even_correct_credentials(
    anon: httpx.AsyncClient, db_sessionmaker: SM, settings: Settings
) -> None:
    await make_user(db_sessionmaker)
    for _ in range(settings.login_max_failures):
        await anon.post("/auth/login", json={"username": USERNAME, "password": "nope"})
    assert (await login(anon)).status_code == 429


@pytest.mark.parametrize(
    ("addr", "same_as"),
    [
        ("2001:db8:1:2::1", "2001:db8:1:2:ffff:ffff:ffff:ffff"),
        ("2001:DB8:1:2:0:0:0:1", "2001:db8:1:2::abcd"),
        ("::ffff:198.51.100.7", "198.51.100.7"),
    ],
)
def test_rate_limit_bucket_normalizes_addresses(addr: str, same_as: str) -> None:
    assert bucket(addr) == bucket(same_as)


def test_rate_limit_bucket_keeps_distinct_clients_apart() -> None:
    assert bucket("2001:db8:1:2::1") != bucket("2001:db8:1:3::1")
    assert bucket("198.51.100.7") != bucket("198.51.100.8")
    assert bucket("not-an-ip") == "not-an-ip"


async def test_ipv6_client_cannot_rotate_addresses_within_its_64(
    app: FastAPI, db_sessionmaker: SM, settings: Settings
) -> None:
    """Regression: the limit was per exact address; one IPv6 /64 has 2^64 of them."""
    await make_user(db_sessionmaker)
    for i in range(settings.login_max_failures):
        async with client_from(app, f"2001:db8:aa:bb::{i + 1:x}") as c:
            resp = await c.post("/auth/login", json={"username": USERNAME, "password": "x"})
            assert resp.status_code == 401
    async with client_from(app, "2001:db8:aa:bb:dead:beef:0:1") as c:
        assert (await login(c)).status_code == 429
    async with client_from(app, "2001:db8:aa:cc::1") as c:  # another /64: not affected
        assert (await login(c)).status_code == 200


async def test_ipv4_mapped_ipv6_shares_the_ipv4_bucket(
    app: FastAPI, db_sessionmaker: SM, settings: Settings
) -> None:
    await make_user(db_sessionmaker)
    for _ in range(settings.login_max_failures):
        async with client_from(app, "198.51.100.77") as c:
            await c.post("/auth/login", json={"username": USERNAME, "password": "x"})
    async with client_from(app, "::ffff:198.51.100.77") as c:
        assert (await login(c)).status_code == 429


# ---- TOTP ------------------------------------------------------------------------------------


async def test_totp_brute_force_is_capped_by_the_rate_limit(
    anon: httpx.AsyncClient, db_sessionmaker: SM, settings: Settings
) -> None:
    secret = await make_user(db_sessionmaker, enable_totp=True)
    assert secret is not None
    good = TOTP(secret).now()
    wrong = [f"{(int(good) + k) % 1_000_000:06d}" for k in range(1, 6)]
    for code in wrong:
        resp = await login(anon, totp=code)
        assert resp.status_code == 401
    # The 6th guess is refused even when it is right: 5 guesses per 15 minutes per IP means
    # ~3/1,000,000 odds each (window of ±1 step), i.e. years for a single address.
    assert (await login(anon, totp=good)).status_code == 429


async def test_totp_rejects_missing_malformed_and_out_of_window_codes(
    app: FastAPI, db_sessionmaker: SM
) -> None:
    secret = await make_user(db_sessionmaker, enable_totp=True)
    assert secret is not None
    gen = TOTP(secret)
    now = time.time()
    cases = [
        None,
        "",
        "12345",
        "1234567",
        "abcdef",
        "１２３４５６",
        gen.at(now - 120),
        gen.at(now + 120),
    ]
    for i, code in enumerate(cases):
        async with client_from(app, f"198.51.100.{i + 10}") as c:
            body = {} if code is None else {"totp": code}
            resp = await login(c, **body)
            assert resp.status_code in (401, 422), (code, resp.text)
    async with client_from(app, "198.51.100.99") as c:
        assert (await login(c, totp=gen.now())).status_code == 200


async def test_totp_code_cannot_be_replayed(app: FastAPI, db_sessionmaker: SM) -> None:
    secret = await make_user(db_sessionmaker, enable_totp=True)
    assert secret is not None
    code = TOTP(secret).now()
    async with client_from(app, "198.51.100.1") as c:
        assert (await login(c, totp=code)).status_code == 200
    async with client_from(app, "198.51.100.2") as c:
        assert (await login(c, totp=code)).status_code == 401


async def test_totp_older_step_is_refused_after_a_newer_one_was_used(
    app: FastAPI, db_sessionmaker: SM
) -> None:
    secret = await make_user(db_sessionmaker, enable_totp=True)
    assert secret is not None
    gen, now = TOTP(secret), time.time()
    async with client_from(app, "198.51.100.1") as c:
        assert (await login(c, totp=gen.at(now + 30))).status_code == 200
    # Still inside the ±1 step window, but not later than the step already used.
    for i, at in enumerate((now, now - 30)):
        async with client_from(app, f"198.51.100.{i + 2}") as c:
            assert (await login(c, totp=gen.at(at))).status_code == 401


async def test_concurrent_logins_with_one_totp_code_succeed_at_most_once(
    app: FastAPI, db_sessionmaker: SM
) -> None:
    secret = await make_user(db_sessionmaker, enable_totp=True)
    assert secret is not None
    code = TOTP(secret).now()

    async def attempt(i: int) -> int:
        async with client_from(app, f"198.51.100.{i + 1}") as c:
            return (await login(c, totp=code)).status_code

    statuses = await asyncio.gather(*(attempt(i) for i in range(6)))
    assert sorted(statuses) == [200] + [401] * 5, statuses


# ---- Timing ----------------------------------------------------------------------------------


async def test_unknown_username_takes_about_as_long_as_a_wrong_password(
    app: FastAPI, db_sessionmaker: SM
) -> None:
    """Loose statistical check of the username-enumeration timing channel (argon2 is spent
    for unknown users too). Medians must be within 2x of each other."""
    await make_user(db_sessionmaker)

    async def timed(username: str, i: int) -> float:
        async with client_from(app, f"10.{i // 250}.{i % 250}.9") as c:
            start = time.perf_counter()
            resp = await c.post("/auth/login", json={"username": username, "password": "x"})
            elapsed = time.perf_counter() - start
            assert resp.status_code == 401
            return elapsed

    known, unknown = [], []
    for i in range(12):
        known.append(await timed(USERNAME, 2 * i))
        unknown.append(await timed(f"nobody-{i}", 2 * i + 1))
    ratio = statistics.median(unknown) / statistics.median(known)
    assert 0.5 < ratio < 2.0, (known, unknown)
    # Same status and body: nothing distinguishes the two cases.
    async with client_from(app, "10.99.0.1") as c:
        a = await c.post("/auth/login", json={"username": USERNAME, "password": "x"})
    async with client_from(app, "10.99.0.2") as c:
        b = await c.post("/auth/login", json={"username": "nobody", "password": "x"})
    assert (a.status_code, a.json()) == (b.status_code, b.json())


# ---- install_id (device reuse on login) ------------------------------------------------------

INSTALL_ID = "0d9c2a5e-1f3b-4c7d-8e6a-9b2f4d1c3e5a"


async def test_install_id_of_another_user_cannot_hijack_their_device(
    app: FastAPI, db_sessionmaker: SM
) -> None:
    """A login reuses only the authenticated user's own devices, never another account's."""
    await make_user(db_sessionmaker)
    # The CLI is single-account; a second account can only exist via the database.
    async with db_sessionmaker() as s, s.begin():
        s.add(User(username="mallory", password_hash=hash_password("mallory's own password")))
    async with client_from(app, "198.51.100.1") as c:
        victim = (await login(c, install_id=INSTALL_ID)).json()
    async with client_from(app, "198.51.100.2") as c:
        resp = await c.post(
            "/auth/login",
            json={
                "username": "mallory",
                "password": "mallory's own password",
                "install_id": INSTALL_ID,
            },
        )
        assert resp.status_code == 200
        mallory = resp.json()
    assert mallory["device_id"] != victim["device_id"]
    claims = claims_of(mallory["access_token"])
    async with db_sessionmaker() as s:
        victim_device = await s.get_one(Device, uuid.UUID(victim["device_id"]))
        mallory_device = await s.get_one(Device, uuid.UUID(mallory["device_id"]))
        victim_user = await s.scalar(select(User.id).where(User.username == USERNAME))
    assert str(claims["sub"]) != str(victim_user)
    assert mallory_device.user_id != victim_device.user_id
    # The victim's device was not touched: its tokens keep working, refresh included.
    assert victim_device.revoked_at is None
    async with client_from(app, "198.51.100.1") as c:
        headers = {"Authorization": f"Bearer {victim['access_token']}"}
        assert (await c.get("/books", headers=headers)).status_code == 200
        resp = await c.post("/auth/refresh", json={"refresh_token": victim["refresh_token"]})
        assert resp.status_code == 200


async def test_install_id_never_skips_the_password(app: FastAPI, db_sessionmaker: SM) -> None:
    await make_user(db_sessionmaker)
    async with client_from(app, "198.51.100.1") as c:
        assert (await login(c, install_id=INSTALL_ID)).status_code == 200
        resp = await c.post(
            "/auth/login",
            json={"username": USERNAME, "password": "wrong", "install_id": INSTALL_ID},
        )
        assert resp.status_code == 401
        resp = await c.post("/auth/login", json={"username": USERNAME, "install_id": INSTALL_ID})
        assert resp.status_code == 422


async def test_install_id_never_skips_totp(app: FastAPI, db_sessionmaker: SM) -> None:
    secret = await make_user(db_sessionmaker, enable_totp=True)
    assert secret is not None
    async with client_from(app, "198.51.100.1") as c:
        first = await login(c, totp=TOTP(secret).now(), install_id=INSTALL_ID)
        assert first.status_code == 200
    for i, extra in enumerate(({}, {"totp": "000000"})):
        async with client_from(app, f"198.51.100.{i + 2}") as c:
            resp = await login(c, install_id=INSTALL_ID, **extra)
            assert resp.status_code == 401, extra
    # The failed attempts did not touch the device: the original tokens still work.
    async with client_from(app, "198.51.100.9") as c:
        resp = await c.post("/auth/refresh", json={"refresh_token": first.json()["refresh_token"]})
        assert resp.status_code == 200
