"""Tiny load generators for a running Kioku API (no external tools needed).

Run from ``backend/`` (uses its virtualenv)::

    uv run python ../bench/backend/load.py login  --base https://api.example --user me
    uv run python ../bench/backend/load.py get    --base ... --token T --path /books -n 200 -c 10
    uv run python ../bench/backend/load.py sse    --base ... --token T --clients 50 --seconds 60
    uv run python ../bench/backend/load.py epub   --out /tmp/book.epub --chars 450000 --chapters 25

``get`` prints p50/p95/p99 latency and requests/s; ``sse`` keeps N event streams open and
prints events received per type, heartbeat spacing and reconnects; ``epub`` writes the
synthetic Vietnamese EPUB used by the performance tests (to try a real upload end to end).
Point it at a test deployment: it is a load generator.
"""

import argparse
import asyncio
import getpass
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))


def _pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, round(p / 100 * len(ordered) + 0.5) - 1))]


async def cmd_login(args: argparse.Namespace) -> None:
    password = getpass.getpass("password: ")
    async with httpx.AsyncClient(base_url=args.base) as http:
        resp = await http.post(
            "/api/v1/auth/login", json={"username": args.user, "password": password}
        )
        resp.raise_for_status()
        print(resp.json()["access_token"])


async def cmd_get(args: argparse.Namespace) -> None:
    headers = {"Authorization": f"Bearer {args.token}"}
    latencies: list[float] = []
    errors = 0
    counter = iter(range(args.n))
    limits = httpx.Limits(max_connections=args.c)
    async with httpx.AsyncClient(base_url=args.base, headers=headers, limits=limits) as http:

        async def worker() -> None:
            nonlocal errors
            for _ in counter:
                t = time.perf_counter()
                resp = await http.get("/api/v1" + args.path)
                latencies.append(time.perf_counter() - t)
                errors += resp.status_code >= 400

        started = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(args.c)))
        wall = time.perf_counter() - started
    ms = [x * 1000 for x in latencies]
    print(
        json.dumps(
            {
                "path": args.path,
                "n": len(ms),
                "concurrency": args.c,
                "errors": errors,
                "p50_ms": round(_pct(ms, 50), 1),
                "p95_ms": round(_pct(ms, 95), 1),
                "p99_ms": round(_pct(ms, 99), 1),
                "req_per_s": round(len(ms) / wall, 1),
            }
        )
    )


async def cmd_sse(args: argparse.Namespace) -> None:
    headers = {"Authorization": f"Bearer {args.token}"}
    events: dict[str, int] = {}
    pings: list[float] = []
    reconnects = 0
    deadline = time.monotonic() + args.seconds

    async def client() -> None:
        nonlocal reconnects
        last_ping: float | None = None
        while time.monotonic() < deadline:
            try:
                async with (
                    httpx.AsyncClient(base_url=args.base, headers=headers, timeout=None) as http,
                    http.stream("GET", "/api/v1/events") as resp,
                ):
                    async for line in resp.aiter_lines():
                        if line.startswith(": ping"):
                            now = time.monotonic()
                            if last_ping is not None:
                                pings.append(now - last_ping)
                            last_ping = now
                        elif line.startswith("event: "):
                            events[line[7:]] = events.get(line[7:], 0) + 1
                        if time.monotonic() >= deadline:
                            return
            except httpx.TransportError:
                pass
            reconnects += 1

    await asyncio.gather(*(client() for _ in range(args.clients)))
    print(
        json.dumps(
            {
                "clients": args.clients,
                "seconds": args.seconds,
                "events": events,
                "reconnects": reconnects,
                "heartbeat_gap_p50_s": round(_pct(pings, 50), 2) if pings else None,
                "heartbeat_gap_max_s": round(max(pings), 2) if pings else None,
            }
        )
    )


def cmd_epub(args: argparse.Namespace) -> None:
    from tests.perf.synthetic import synthetic_epub

    data, chars = synthetic_epub(chapters=args.chapters, total_chars=args.chars, seed=args.seed)
    Path(args.out).write_bytes(data)
    print(f"{args.out}: {len(data)} bytes, {chars} chars, {args.chapters} chapters")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("login")
    p.add_argument("--base", required=True)
    p.add_argument("--user", required=True)
    p = sub.add_parser("get")
    p.add_argument("--base", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--path", required=True, help="e.g. /books, /processing")
    p.add_argument("-n", type=int, default=200)
    p.add_argument("-c", type=int, default=10)
    p = sub.add_parser("sse")
    p.add_argument("--base", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--clients", type=int, default=50)
    p.add_argument("--seconds", type=float, default=60)
    p = sub.add_parser("epub")
    p.add_argument("--out", required=True)
    p.add_argument("--chars", type=int, default=450_000)
    p.add_argument("--chapters", type=int, default=25)
    p.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    if args.cmd == "epub":
        cmd_epub(args)
    else:
        asyncio.run({"login": cmd_login, "get": cmd_get, "sse": cmd_sse}[args.cmd](args))


if __name__ == "__main__":
    main()
