"""SSE fan-out under load (T4 §6), against a real uvicorn process.

The API runs as its own process (``uvicorn app.main:app``) on a free port, with the library of
:mod:`tests.perf.library` (100 books, 2,500 queued jobs) so the hub's server-side ETA
recomputation does real work while events flow. Clients run in the test process.

* 50 clients, then a burst of 1,000 ``progress`` NOTIFYs (each its own transaction, as
  workers send them): delivery latency NOTIFY -> client, drops, server RSS;
* a client that never reads its socket during a 5,000-event burst: server memory stays
  bounded (per-client queue of ``sse_client_queue_size``) and the other clients keep up;
* heartbeat spacing on an idle stream (``SSE_HEARTBEAT_S`` = 2 here; 15 in production).
"""

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg
import pytest
from sqlalchemy import make_url

from app.cli import create_user
from app.core.db import make_engine, make_sessionmaker
from app.core.events import RENDER_EVENTS, to_conninfo
from tests.conftest import BACKEND_DIR
from tests.perf.library import seed_library
from tests.perf.stats import percentile

pytestmark = [pytest.mark.perf, pytest.mark.integration]

PASSWORD = "correct horse battery staple"
TOTP_KEY = "perf-totp-key"
HEARTBEAT_S = 2.0
CLIENTS = 50
BURST = 1_000


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _rss_mib(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True)
    return int(out.stdout.strip() or 0) / 1024


@dataclass
class Client:
    received: dict[int, float] = field(default_factory=dict)  # seq -> latency s
    events: dict[str, int] = field(default_factory=dict)
    pings: list[float] = field(default_factory=list)
    ready: asyncio.Event = field(default_factory=asyncio.Event)


async def _consume(http: httpx.AsyncClient, token: str, client: Client) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    async with http.stream("GET", "/api/v1/events", headers=headers, timeout=None) as resp:
        assert resp.status_code == 200
        event = None
        async for line in resp.aiter_lines():
            now = time.time()
            if line.startswith("retry:"):
                client.ready.set()
            elif line.startswith(": ping"):
                client.pings.append(time.monotonic())
            elif line.startswith("event: "):
                event = line[7:]
                client.events[event] = client.events.get(event, 0) + 1
            elif line.startswith("data: ") and event == "progress":
                data = json.loads(line[6:])
                if "seq" in data:
                    client.received[data["seq"]] = now - data["t"]


async def _burst(conninfo: str, n: int, start: int = 0) -> float:
    """``n`` progress NOTIFYs, each in its own (autocommit) transaction. Returns the wall."""
    started = time.perf_counter()
    async with await psycopg.AsyncConnection.connect(conninfo, autocommit=True) as conn:
        for seq in range(start, start + n):
            payload = {"type": "progress", "data": {"book_id": "b", "seq": seq, "t": time.time()}}
            await conn.execute("SELECT pg_notify(%s, %s)", (RENDER_EVENTS, json.dumps(payload)))
    return time.perf_counter() - started


@contextlib.asynccontextmanager
async def _server(db_url: str) -> AsyncIterator[tuple[str, int]]:
    port = _free_port()
    env = os.environ | {
        "ENVIRONMENT": "test",
        "DATABASE_URL": db_url,
        "JWT_SECRET": "perf-jwt-secret-at-least-32-bytes-long!!",
        "TOTP_ENCRYPTION_KEY": TOTP_KEY,
        "SSE_HEARTBEAT_S": str(HEARTBEAT_S),
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
        "--no-access-log",
        cwd=BACKEND_DIR,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(base_url=base) as http:
            for _ in range(200):
                with contextlib.suppress(httpx.TransportError):
                    if (await http.get("/healthz")).status_code == 200:
                        break
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError("uvicorn did not start")
        yield base, proc.pid
    finally:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 10)
        except TimeoutError:
            proc.kill()
            await proc.wait()


async def _wait(predicate: Callable[[], bool], within_s: float) -> bool:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


async def test_sse_fanout(
    fresh_db: Callable[[str], Awaitable[str]], record: Callable[[str, dict[str, Any]], None]
) -> None:
    url = await fresh_db("perf_sse")
    engine = make_engine(url)
    await seed_library(engine, books=100, chapters=25, segments=0)
    await create_user(
        make_sessionmaker(engine),
        username="me",
        password=PASSWORD,
        enable_totp=False,
        force_reset_password=False,
        totp_key=TOTP_KEY,
    )
    await engine.dispose()
    conninfo = to_conninfo(make_url(url).render_as_string(hide_password=False))
    out: dict[str, Any] = {"clients": CLIENTS, "burst": BURST}

    async with _server(url) as (base, pid):
        limits = httpx.Limits(max_connections=CLIENTS + 10)
        async with httpx.AsyncClient(base_url=base, limits=limits) as http:
            login = await http.post(
                "/api/v1/auth/login", json={"username": "me", "password": PASSWORD}
            )
            token = login.json()["access_token"]
            out["server_rss_idle_mib"] = round(_rss_mib(pid), 1)

            clients = [Client() for _ in range(CLIENTS)]
            tasks = [asyncio.create_task(_consume(http, token, c)) for c in clients]
            await asyncio.wait_for(asyncio.gather(*(c.ready.wait() for c in clients)), 30)
            await asyncio.sleep(0.5)  # every subscription registered in the hub
            out["server_rss_50_clients_mib"] = round(_rss_mib(pid), 1)

            # -- burst of 1,000 events to 50 clients ----------------------------------------
            out["burst_send_s"] = round(await _burst(conninfo, BURST), 3)
            await _wait(lambda: all(len(c.received) >= BURST for c in clients), 30)
            lat = [v for c in clients for v in c.received.values()]
            out["delivered"] = len(lat)
            out["expected"] = BURST * CLIENTS
            out["latency_p50_ms"] = round(percentile(lat, 50) * 1000, 1)
            out["latency_p95_ms"] = round(percentile(lat, 95) * 1000, 1)
            out["latency_p99_ms"] = round(percentile(lat, 99) * 1000, 1)
            out["latency_max_ms"] = round(max(lat) * 1000, 1)
            out["resync_events"] = sum(c.events.get("resync", 0) for c in clients)
            out["eta_events_per_client"] = max(c.events.get("eta", 0) for c in clients)
            out["server_rss_after_burst_mib"] = round(_rss_mib(pid), 1)

            # -- heartbeat on the now idle streams ------------------------------------------
            for c in clients:
                c.pings.clear()
            await asyncio.sleep(HEARTBEAT_S * 3 + 0.5)
            gaps = [b - a for c in clients for a, b in zip(c.pings, c.pings[1:], strict=False)]
            out["heartbeat_configured_s"] = HEARTBEAT_S
            out["heartbeat_gap_p50_s"] = round(percentile(gaps, 50), 2) if gaps else None
            out["heartbeat_gap_max_s"] = round(max(gaps), 2) if gaps else None

            # -- a client that never reads, during a 5,000-event burst ----------------------
            reader, writer = await asyncio.open_connection("127.0.0.1", int(base.rsplit(":", 1)[1]))
            writer.write(
                (
                    "GET /api/v1/events HTTP/1.1\r\nHost: x\r\n"
                    f"Authorization: Bearer {token}\r\n\r\n"
                ).encode()
            )
            await writer.drain()
            await asyncio.sleep(0.5)
            rss_before = _rss_mib(pid)
            for c in clients:
                c.received.clear()
            slow_burst = 5_000
            out["slow_client_burst_send_s"] = round(
                await _burst(conninfo, slow_burst, start=BURST), 3
            )
            await _wait(lambda: all(len(c.received) >= slow_burst for c in clients), 60)
            lat = [v for c in clients for v in c.received.values()]
            out["slow_client_burst"] = slow_burst
            out["slow_client_others_delivered"] = len(lat)
            out["slow_client_others_latency_p95_ms"] = round(percentile(lat, 95) * 1000, 1)
            out["slow_client_server_rss_growth_mib"] = round(_rss_mib(pid) - rss_before, 1)
            writer.close()

            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    record("sse", out)
    assert out["delivered"] == out["expected"]
    assert out["latency_p95_ms"] < 10_000
    assert out["slow_client_server_rss_growth_mib"] < 100
