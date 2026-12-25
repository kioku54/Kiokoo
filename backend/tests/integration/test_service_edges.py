"""Service-level edge paths not reachable (or not cheaply reachable) through the API:
password rehash on login, job stop reasons, handler registry guards, malformed dispatcher
state, non-editable book fields and resegmenting a vanished book."""

import uuid
from datetime import UTC, datetime

import pytest
from argon2 import PasswordHasher
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import passwords, service
from app.books.resegment import ResegmentError, resegment_book
from app.books.service import update_book
from app.core.config import Settings
from app.core.db import session_scope
from app.core.errors import NotFoundError
from app.core.storage import Storage
from app.eta.inputs import DISPATCHER_OVERHEAD_KEY, load_dispatcher_state
from app.jobs import queue
from app.jobs.registry import JobContext, StopReason, register
from app.models import Book, JobKind, Render, Setting, User
from tests.factories import make_book
from tests.integration.jobs.helpers import add_job

pytestmark = pytest.mark.integration

SM = async_sessionmaker[AsyncSession]
SETTINGS = Settings(
    jwt_secret="test-jwt-secret-at-least-32-bytes-long",  # pyright: ignore[reportArgumentType]
    totp_encryption_key="k",  # pyright: ignore[reportArgumentType]
)


async def test_login_upgrades_a_weak_password_hash(db_sessionmaker: SM) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("pw")
    async with session_scope(db_sessionmaker) as s:
        s.add(User(username="u", password_hash=weak))
    async with session_scope(db_sessionmaker) as s:
        pair = await service.login(
            s, SETTINGS, username="u", password="pw", totp_code=None, device_name=None, ip="::1"
        )
    assert pair.access_token
    async with db_sessionmaker() as s:
        stored = await s.scalar(select(User.password_hash).where(User.username == "u"))
    assert stored and stored != weak
    assert passwords.verify_password(stored, "pw") and not passwords.needs_rehash(stored)


# ---- jobs.registry ----------------------------------------------------------------------


async def test_stop_reasons(db_sessionmaker: SM) -> None:
    sm = db_sessionmaker
    refs = await make_book(sm)
    await add_job(sm, JobKind.SEND_PUSH)
    await add_job(sm, JobKind.SYNTH_CHAPTER, render_id=refs.render_id)
    plain = await queue.claim(sm, (JobKind.SEND_PUSH,), "t")
    rendered = await queue.claim(sm, (JobKind.SYNTH_CHAPTER,), "t")
    assert plain is not None and rendered is not None

    ctx = JobContext(job=plain, sessionmaker=sm, storage=None, settings=SETTINGS)  # type: ignore[arg-type]
    assert await ctx.stop_reason() is None  # no render to pause or cancel
    ctx.lease_lost = True
    assert ctx.stopping and await ctx.stop_reason() is StopReason.LEASE_LOST
    ctx.shutdown.set()
    assert await ctx.stop_reason() is StopReason.SHUTDOWN  # shutdown wins

    ctx = JobContext(job=rendered, sessionmaker=sm, storage=None, settings=SETTINGS)  # type: ignore[arg-type]
    assert await ctx.stop_reason() is None
    async with session_scope(sm) as s:  # the render (and its book) was deleted meanwhile
        await s.execute(delete(Render).where(Render.id == refs.render_id))
    assert await ctx.stop_reason() is StopReason.CANCELLED
    assert await ctx.should_stop()


def test_register_refuses_a_second_handler() -> None:
    async def one(ctx: JobContext) -> None: ...

    async def two(ctx: JobContext) -> None: ...

    from app.jobs import registry

    kind = JobKind.SEND_PUSH
    saved = registry.HANDLERS.get(kind)
    try:
        registry.HANDLERS.pop(kind, None)
        register(kind)(one)
        register(kind)(one)  # re-registering the same function (module reload) is fine
        with pytest.raises(ValueError, match="already registered"):
            register(kind)(two)
    finally:
        if saved is not None:
            registry.HANDLERS[kind] = saved
        else:
            registry.HANDLERS.pop(kind, None)


# ---- eta.inputs -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        ("not a date", None),
        ("2026-12-25T10:00:00", datetime(2026, 12, 25, 10, 0, tzinfo=UTC)),  # naive → UTC
        ("2026-12-25T10:00:00+00:00", datetime(2026, 12, 25, 10, 0, tzinfo=UTC)),
    ],
)
async def test_dispatcher_state_tolerates_bad_timestamps(
    db_sessionmaker: SM, at: str, expected: datetime | None
) -> None:
    async with session_scope(db_sessionmaker) as s:
        s.add(Setting(key=DISPATCHER_OVERHEAD_KEY, value={"ewma_s": 1.5, "at": at}))
    async with db_sessionmaker() as s:
        state = await load_dispatcher_state(s)
    assert state.last_request_at == expected
    assert state.overhead_ewma_s == 1.5 and not state.waiting_for_gpu


# ---- books ------------------------------------------------------------------------------


async def test_update_book_rejects_non_editable_fields(
    db_sessionmaker: SM, minio_storage: Storage
) -> None:
    refs = await make_book(db_sessionmaker)
    async with db_sessionmaker() as s:
        with pytest.raises(ValueError, match="not editable"):
            await update_book(s, minio_storage, SETTINGS, refs.book_id, {"status": "ready"})
        with pytest.raises(NotFoundError):
            await update_book(s, minio_storage, SETTINGS, uuid.uuid4(), {"title": "x"})
    async with db_sessionmaker() as s:
        book = await s.get(Book, refs.book_id)
        assert book is not None and book.status == "ready"


async def test_resegment_unknown_book(db_sessionmaker: SM, minio_storage: Storage) -> None:
    async with db_sessionmaker() as s:
        with pytest.raises(ResegmentError, match="not found"):
            await resegment_book(s, minio_storage, SETTINGS, uuid.uuid4())
