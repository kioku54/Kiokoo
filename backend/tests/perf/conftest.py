"""Performance tests (task T4): ``make test-perf``.

They are excluded from the default ``pytest`` run: nothing in this directory is even collected
unless ``KIOKU_PERF=1``. Every test is marked ``perf`` and ``integration`` (Docker needed).

Each test records its measurements with the ``record`` fixture; at the end of the session they
are written to ``bench/backend/results/perf-results.json`` (and printed), which is what
``docs/perf-report.md`` is built from. Assertions are deliberately loose (a few times the
measured value): they catch regressions by orders of magnitude, not noise.
"""

import asyncio
import contextlib
import json
import os
import platform
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.db import make_engine, make_sessionmaker
from tests.conftest import alembic_config, create_database

if not os.environ.get("KIOKU_PERF"):
    collect_ignore_glob = ["test_*.py"]

REPO_DIR = Path(__file__).resolve().parents[3]
RESULTS_FILE = REPO_DIR / "bench" / "backend" / "results" / "perf-results.json"

_results: dict[str, Any] = {}
# Host load check per test: the same fixed work timed before each test, so results taken on a
# busy machine can be recognised (and scaled). Quiet Apple M1 reference: python ~40 ms,
# postgres ~70 ms.
_calibration: dict[str, dict[str, float]] = {}
PY_CALIBRATION_LOOPS = 1_000_000
PG_CALIBRATION_SQL = "SELECT count(*) FROM generate_series(1, 1000000)"


def _python_calibration_ms() -> float:
    started = time.perf_counter()
    total = 0
    for i in range(PY_CALIBRATION_LOOPS):
        total += i
    return round((time.perf_counter() - started) * 1000, 1)


def _environment() -> dict[str, Any]:
    env: dict[str, Any] = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpus": os.cpu_count(),
    }
    try:
        import docker

        info = docker.from_env().info()
        env["docker"] = {
            "version": info.get("ServerVersion"),
            "cpus": info.get("NCPU"),
            "mem_gb": round(info.get("MemTotal", 0) / 2**30, 1),
        }
    except Exception:
        pass
    if platform.system() == "Darwin":
        with contextlib.suppress(OSError):
            env["cpu"] = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True
            ).stdout.strip()
    return env


@pytest.fixture(scope="session", autouse=True)
def _quiet_logs() -> None:
    """INFO logs (one per claim/batch) would flood the output; their cost is negligible."""
    from app.core.logging import configure_logging

    configure_logging("WARNING", json=True)


@pytest.fixture(autouse=True)
def _calibrate(request: pytest.FixtureRequest) -> None:
    _calibration.setdefault(request.node.name, {})["python_1m_loop_ms"] = _python_calibration_ms()


@pytest.fixture(scope="session")
def record() -> Iterator[Callable[[str, dict[str, Any]], None]]:
    """``record(section, values)``: merge ``values`` into the results under ``section``."""

    def add(section: str, values: dict[str, Any]) -> None:
        _results.setdefault(section, {}).update(values)
        shown = {k: v for k, v in values.items() if k != "plans"}  # plans: in the JSON only
        print(f"\n[perf] {section}: {json.dumps(shown, ensure_ascii=False, default=str)}")

    yield add
    if not _results:
        return
    RESULTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    previous: dict[str, Any] = {}
    if RESULTS_FILE.exists():  # keep sections of tests not run this time (-k)
        previous = json.loads(RESULTS_FILE.read_text()).get("results", {})
    payload = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": _environment(),
        "calibration": {
            "reference_quiet_m1": {"python_1m_loop_ms": 40, "postgres_1m_series_ms": 70},
            "per_test": _calibration,
        },
        "results": previous | _results,
    }
    RESULTS_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n")


@pytest.fixture(scope="session")
def fresh_db(pg_url: str) -> Callable[[str], Awaitable[str]]:
    """``await fresh_db(name)``: a new database migrated to head; returns its URL."""

    async def make(name: str) -> str:
        url = await create_database(pg_url, name)
        await asyncio.to_thread(command.upgrade, alembic_config(url), "head")
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                started = time.perf_counter()
                await conn.execute(text(PG_CALIBRATION_SQL))
                elapsed = round((time.perf_counter() - started) * 1000, 1)
        finally:
            await engine.dispose()
        _calibration.setdefault(f"db:{name}", {})["postgres_1m_series_ms"] = elapsed
        return url

    return make


@pytest.fixture
async def perf_engine(
    fresh_db: Callable[[str], Awaitable[str]], request: pytest.FixtureRequest
) -> AsyncIterator[AsyncEngine]:
    """Engine on a fresh database named after the test (pool sized for concurrent workers)."""
    name = "perf_" + request.node.name.lower().replace("[", "_").replace("]", "")[:40]
    url = await fresh_db(name)
    engine = make_engine(url, pool_size=20, max_overflow=10)
    yield engine
    await engine.dispose()


@pytest.fixture
def perf_sm(perf_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_sessionmaker(perf_engine)
