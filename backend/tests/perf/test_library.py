"""API latency and database cost of a full library (T4 §5 and §7).

One database seeded once for the module (:mod:`tests.perf.library`): 100 books x 25
chapters x 90 segments (225k segment rows, Part II §2), plus one 200-chapter book; every book
has a finished old render and a default render whose chapters are all queued (2,700
``synth_chapter`` jobs: the whole library waiting, the worst case for ``GET /processing``).

The API runs in-process (``httpx.ASGITransport``): latencies include routing, auth,
serialization and the database round trips, not the network or TLS. ``concurrency`` requests
are in flight at once from the same event loop.
"""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api.deps import get_session_factory
from app.cli import create_user
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_sessionmaker
from app.core.storage import Storage, get_storage
from app.eta.estimate import estimate
from app.eta.inputs import compute_estimate, load_assembling, load_params, load_synth_jobs, utcnow
from app.jobs import queue
from app.jobs.worker import ROLE_KINDS, Role
from app.main import API_PREFIX, create_app
from app.models import Chapter, ChapterAudio, ChapterAudioStatus, Job, JobStatus, Render
from app.processing.hub import EventHub
from app.render.plan import load_chapter_plan
from tests.perf.library import Library, seed_library
from tests.perf.sqlplan import capture_sql, explain
from tests.perf.stats import summary_ms

pytestmark = [pytest.mark.perf, pytest.mark.integration]

SM = async_sessionmaker[AsyncSession]
PASSWORD = "correct horse battery staple"
TOTP_KEY = "perf-totp-key"


class Env:
    engine: AsyncEngine
    sm: SM
    lib: Library
    client: httpx.AsyncClient
    seed_s: float


@pytest.fixture(scope="module")
async def env(
    fresh_db: Callable[[str], Awaitable[str]], minio_storage: Storage
) -> AsyncIterator[Env]:
    e = Env()
    url = await fresh_db("perf_library")
    e.engine = make_engine(url, pool_size=10, max_overflow=10)
    e.sm = make_sessionmaker(e.engine)
    started = time.perf_counter()
    e.lib = await seed_library(e.engine, books=100, chapters=25, segments=90, big_chapters=200)
    e.seed_s = time.perf_counter() - started
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        jwt_secret="perf-jwt-secret-at-least-32-bytes-long!!",  # pyright: ignore[reportArgumentType]
        totp_encryption_key=TOTP_KEY,  # pyright: ignore[reportArgumentType]
    )
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: e.sm
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage] = lambda: minio_storage
    await create_user(
        e.sm,
        username="me",
        password=PASSWORD,
        enable_totp=False,
        force_reset_password=False,
        totp_key=TOTP_KEY,
    )
    transport = httpx.ASGITransport(app=app, client=("203.0.113.10", 50000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://t{API_PREFIX}") as c:
        resp = await c.post("/auth/login", json={"username": "me", "password": PASSWORD})
        assert resp.status_code == 200, resp.text
        c.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"
        e.client = c
        yield e
    await e.engine.dispose()


async def _load(
    n: int, concurrency: int, request: Callable[[int], Awaitable[httpx.Response]]
) -> dict[str, Any]:
    latencies: list[float] = []
    counter = iter(range(n))

    async def worker() -> None:
        for i in counter:
            t = time.perf_counter()
            resp = await request(i)
            latencies.append(time.perf_counter() - t)
            assert resp.status_code == 200, resp.text

    started, cpu = time.perf_counter(), time.process_time()
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    wall, cpu = time.perf_counter() - started, time.process_time() - cpu
    return summary_ms(latencies) | {
        "concurrency": concurrency,
        "req_per_s": round(n / wall, 1),
        # Python CPU (client + in-process API) per request: independent of DB/host contention.
        "python_cpu_ms_per_req": round(cpu / n * 1000, 2),
    }


async def _ids(e: Env) -> dict[str, Any]:
    async with e.sm() as s:
        renders = (
            await s.execute(
                select(Render.book_id, Render.id, Chapter.id, Chapter.idx)
                .join(Chapter, Chapter.book_id == Render.book_id)
                .where(Render.is_default)
                .order_by(Render.book_id, Chapter.idx)
            )
        ).all()
        done = (
            await s.execute(
                select(ChapterAudio.render_id, ChapterAudio.chapter_id)
                .where(ChapterAudio.status == ChapterAudioStatus.DONE)
                .limit(200)
            )
        ).all()
    by_book: dict[uuid.UUID, list[tuple[uuid.UUID, uuid.UUID]]] = {}
    for book_id, render_id, chapter_id, _ in renders:
        by_book.setdefault(book_id, []).append((render_id, chapter_id))
    return {"by_book": by_book, "done": done}


async def test_api_latency(env: Env, record: Callable[[str, dict[str, Any]], None]) -> None:
    e, c = env, env.client
    ids = await _ids(e)
    books = list(ids["by_book"])
    async with e.sm() as s:
        queued = await s.scalar(
            select(func.count()).select_from(Job).where(Job.status == JobStatus.QUEUED)
        )
    out: dict[str, Any] = {
        "seed_s": round(e.seed_s, 1),
        "books": len(books),
        "queued_jobs": queued,
    }

    # Library
    resp = await c.get("/books")
    out["books_list_bytes"] = len(resp.content)
    out["GET /books"] = await _load(100, 1, lambda i: c.get("/books"))
    out["GET /books (x10 concurrent)"] = await _load(200, 10, lambda i: c.get("/books"))

    # Book details, 200 chapters
    assert e.lib.big_book_id is not None
    big = f"/books/{e.lib.big_book_id}"
    out["GET /books/{id} 200 chapters"] = await _load(100, 1, lambda i: c.get(big))
    out["GET /books/{id} 25 chapters"] = await _load(
        100, 1, lambda i: c.get(f"/books/{books[i % len(books)]}")
    )

    # Processing screen (every book unfinished)
    resp = await c.get("/processing")
    assert len(resp.json()["books"]) == len(books)
    out["processing_bytes"] = len(resp.content)
    out["GET /processing"] = await _load(30, 1, lambda i: c.get("/processing"))
    out["GET /processing/{id} 200 chapters"] = await _load(
        30, 1, lambda i: c.get(f"/processing/{e.lib.big_book_id}")
    )

    # Listening position sync (also promotes the lookahead chapters)
    now = datetime.now(UTC)

    def put_progress(i: int) -> Awaitable[httpx.Response]:
        book = books[i % len(books)]
        chapters = ids["by_book"][book]
        render_id, chapter_id = chapters[(i // len(books)) % len(chapters)]
        return c.put(
            f"/books/{book}/progress",
            json={
                "render_id": str(render_id),
                "chapter_id": str(chapter_id),
                "position_ms": 1000 * i,
                "speed": 1.25,
                "updated_at": (now + timedelta(milliseconds=i)).isoformat(),
            },
        )

    out["PUT /books/{id}/progress"] = await _load(300, 1, put_progress)
    out["PUT /books/{id}/progress (x10 concurrent)"] = await _load(300, 10, put_progress)

    # Play: presigned URLs of a finished chapter (Part II §1: playback starts < 1 s)
    done = ids["done"]
    out["GET audio URLs"] = await _load(
        100,
        1,
        lambda i: c.get(
            f"/renders/{done[i % len(done)][0]}/chapters/{done[i % len(done)][1]}/audio"
        ),
    )
    out["GET /chapters/{id}/text"] = await _load(
        100, 1, lambda i: c.get(f"/chapters/{done[i % len(done)][1]}/text")
    )
    record("api", out)
    assert out["GET /processing"]["p95_ms"] < 5_000
    assert out["PUT /books/{id}/progress"]["p95_ms"] < 1_000


async def test_eta_computation(env: Env, record: Callable[[str, dict[str, Any]], None]) -> None:
    """Part II §5: "with a few hundred jobs each run takes a few milliseconds"."""
    e = env
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    out: dict[str, Any] = {}
    load_t: list[float] = []
    total_t: list[float] = []
    load_cpu = 0.0
    async with e.sm() as s:
        now = utcnow()
        jobs = await load_synth_jobs(s)
        params = await load_params(s, settings, now)
        assembling = await load_assembling(s)
    for _ in range(20):
        async with e.sm() as s:
            t, cpu = time.perf_counter(), time.process_time()
            await load_synth_jobs(s)
            await load_params(s, settings, now)
            await load_assembling(s)
            load_t.append(time.perf_counter() - t)
            load_cpu += time.process_time() - cpu
            t = time.perf_counter()
            await compute_estimate(s, settings, now)
            total_t.append(time.perf_counter() - t)
    # The simulation is pure Python: CPU time is the meaningful number on a busy host.
    est = estimate(now, jobs, params, assembling)
    for n in (300, len(jobs)):
        cpu = time.process_time()
        for _ in range(20):
            estimate(now, jobs[:n], params, assembling)
        out[f"simulate_{n}_jobs_cpu_ms"] = round((time.process_time() - cpu) / 20 * 1000, 2)
    out["jobs"] = len(jobs)
    out["renders"] = len(est.renders)
    out["load_inputs"] = summary_ms(load_t)
    out["load_inputs_python_cpu_ms"] = round(load_cpu / 20 * 1000, 1)
    out["compute_estimate_total"] = summary_ms(total_t)

    # The SSE hub recomputes the whole Processing view (ETA included) in the API's event loop
    # at most every eta_event_min_interval_s while clients are connected: it blocks the loop.
    hub = EventHub(settings, e.sm)
    hub.subscribe()
    hub_wall: list[float] = []
    hub_cpu = 0.0
    for _ in range(5):
        t, cpu = time.perf_counter(), time.process_time()
        await hub.recompute_eta()
        hub_wall.append(time.perf_counter() - t)
        hub_cpu += time.process_time() - cpu
    out["hub_recompute_eta"] = summary_ms(hub_wall)
    out["hub_recompute_eta_python_cpu_ms"] = round(hub_cpu / 5 * 1000, 1)
    record("eta", out)
    assert out[f"simulate_{len(jobs)}_jobs_cpu_ms"] < 200


async def test_db_sizes_and_plans(env: Env, record: Callable[[str, dict[str, Any]], None]) -> None:
    e, c = env, env.client
    async with e.sm() as s:
        rows = (
            await s.execute(
                text(
                    """
                    SELECT c.relname, c.reltuples::bigint,
                           pg_table_size(c.oid), pg_indexes_size(c.oid),
                           pg_total_relation_size(c.oid)
                    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind = 'r'
                    ORDER BY pg_total_relation_size(c.oid) DESC
                    """
                )
            )
        ).all()
        indexes = (
            await s.execute(
                text(
                    "SELECT indexrelname, pg_relation_size(indexrelid) FROM pg_stat_user_indexes "
                    "ORDER BY 2 DESC LIMIT 12"
                )
            )
        ).all()
        db_size = await s.scalar(text("SELECT pg_database_size(current_database())"))
    mib = 2**20
    sizes = {
        name: {
            "rows": rows_,
            "table_mib": round(t / mib, 2),
            "indexes_mib": round(i / mib, 2),
            "total_mib": round(total / mib, 2),
        }
        for name, rows_, t, i, total in rows
        if total > 64 * 1024
    }

    ids = await _ids(e)
    book = next(iter(ids["by_book"]))
    render_id, chapter_id = ids["by_book"][book][5]
    flows: dict[str, Callable[[], Awaitable[Any]]] = {
        "GET /books": lambda: c.get("/books"),
        "GET /processing": lambda: c.get("/processing"),
        "GET /books/{id} (200 ch)": lambda: c.get(f"/books/{e.lib.big_book_id}"),
        "PUT progress": lambda: c.put(
            f"/books/{book}/progress",
            json={
                "render_id": str(render_id),
                "chapter_id": str(chapter_id),
                "position_ms": 5,
                "updated_at": datetime.now(UTC).isoformat(),
            },
        ),
        "load_chapter_plan": lambda: _plan(e.sm, render_id, chapter_id),
        "claim (dispatcher)": lambda: _claim_and_release(e.sm),
    }
    plans: dict[str, list[dict[str, Any]]] = {}
    seq_scans: dict[str, list[str]] = {}
    for name, flow in flows.items():
        with capture_sql(e.engine) as captured:
            await flow()
        found = []
        async with e.sm() as s:
            for q in captured:
                if not q.statement.lstrip().upper().startswith(("SELECT", "UPDATE", "INSERT")):
                    continue
                if "pg_notify" in q.statement or "pg_advisory" in q.statement:
                    continue
                plan = await explain(s, q)
                found.append(
                    {
                        "sql": " ".join(q.statement.split())[:300],
                        "execution_ms": plan.execution_ms,
                        "seq_scans": plan.seq_scans,
                        "plan": plan.text,
                    }
                )
        found.sort(key=lambda r: -r["execution_ms"])
        plans[name] = found[:4]
        big_tables = {"segments", "jobs", "chapter_audio", "chapters"}
        seq_scans[name] = sorted({t for r in found for t in r["seq_scans"] if t in big_tables})
    record(
        "db",
        {
            "database_mib": round(db_size / mib, 1),
            "tables": sizes,
            "largest_indexes_mib": {n: round(sz / mib, 2) for n, sz in indexes},
            "seq_scans_on_big_tables": seq_scans,
            "slowest_statement_ms": {
                name: (found[0]["execution_ms"] if found else None) for name, found in plans.items()
            },
            "plans": plans,
        },
    )


async def _plan(sm: SM, render_id: uuid.UUID, chapter_id: uuid.UUID) -> None:
    async with sm() as s:
        await load_chapter_plan(s, render_id, chapter_id)


async def _claim_and_release(sm: SM) -> None:
    job = await queue.claim(sm, ROLE_KINDS[Role.DISPATCHER], "perf")
    assert job is not None
    await queue.requeue_if_running(sm, job)
