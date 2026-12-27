"""Alembic migrations vs models: round trip, no drift, CHECK constraints, cascades."""

import asyncio
import re
import uuid
from enum import StrEnum
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import make_engine, session_scope
from app.models import (
    Base,
    Book,
    BookFormat,
    Bookmark,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    EtaSample,
    Job,
    JobKind,
    JobStatus,
    Lexicon,
    PlaybackProgress,
    Render,
    Segment,
    SegmentFailure,
    SegmentKind,
    Voice,
    VoiceKind,
)
from tests.conftest import alembic_config

pytestmark = pytest.mark.integration


async def _table_names(url: str) -> set[str]:
    engine = make_engine(url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            return set(rows.scalars())
    finally:
        await engine.dispose()


async def test_upgrade_downgrade_upgrade(empty_db_url: str) -> None:
    cfg = alembic_config(empty_db_url)
    model_tables = set(Base.metadata.tables)

    await asyncio.to_thread(command.upgrade, cfg, "head")
    assert await _table_names(empty_db_url) == model_tables | {"alembic_version"}

    await asyncio.to_thread(command.downgrade, cfg, "base")
    assert await _table_names(empty_db_url) == {"alembic_version"}

    await asyncio.to_thread(command.upgrade, cfg, "head")
    assert await _table_names(empty_db_url) == model_tables | {"alembic_version"}


async def test_models_match_migration(migrated_db_url: str) -> None:
    """Autogenerate finds nothing to do: models and 0001_initial describe the same schema."""

    def diff(conn: Connection) -> list[Any]:
        ctx = MigrationContext.configure(
            conn, opts={"compare_type": True, "compare_server_default": True}
        )
        return compare_metadata(ctx, Base.metadata)

    engine = make_engine(migrated_db_url)
    try:
        async with engine.connect() as conn:
            changes = await conn.run_sync(diff)
    finally:
        await engine.dispose()
    assert changes == []


# (table, constraint suffix, enum) for every enum-like text column.
ENUM_CHECKS: list[tuple[str, str, type[StrEnum]]] = [
    ("books", "status", BookStatus),
    ("books", "format", BookFormat),
    ("segments", "kind", SegmentKind),
    ("voices", "kind", VoiceKind),
    ("chapter_audio", "status", ChapterAudioStatus),
    ("jobs", "status", JobStatus),
    ("jobs", "kind", JobKind),
]


async def test_check_constraints_match_enums(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """The literals frozen in the migration equal the app enums (autogenerate can't see CHECKs)."""
    async with session_scope(db_sessionmaker) as s:
        rows = await s.execute(
            text(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
            )
        )
        defs: dict[str, str] = {name: definition for name, definition in rows}

    expected_names = {f"ck_{table}_{col}" for table, col, _ in ENUM_CHECKS}
    assert set(defs) == expected_names
    for table, col, enum_cls in ENUM_CHECKS:
        literals = set(re.findall(r"'([^']*)'::text", defs[f"ck_{table}_{col}"]))
        assert literals == {m.value for m in enum_cls}, f"ck_{table}_{col}"


async def _seed(s: AsyncSession) -> dict[str, Any]:
    """One book with a chapter, segment, render, chapter_audio and job (plus extras)."""
    book = Book(
        status=BookStatus.READY,
        source_key="books/x/source.epub",
        source_sha=uuid.uuid4().hex,
        format=BookFormat.EPUB,
        title="Sách",
    )
    voice = Voice(name="Ngọc", kind=VoiceKind.PRESET, engine="vieneu")
    s.add_all([book, voice])
    await s.flush()
    chapter = Chapter(book_id=book.id, idx=0, title="Chương 1")
    render = Render(book_id=book.id, voice_id=voice.id, engine="vieneu", engine_version="3")
    s.add_all([chapter, render])
    await s.flush()
    s.add_all(
        [
            Segment(
                chapter_id=chapter.id,
                idx=0,
                para_idx=0,
                kind=SegmentKind.BODY,
                text_display="Xin chào.",
                text_tts="xin chào.",
                text_hash="h",
                pause_after_ms=300,
            ),
            ChapterAudio(
                render_id=render.id, chapter_id=chapter.id, status=ChapterAudioStatus.PENDING
            ),
            Job(
                kind=JobKind.SYNTH_CHAPTER,
                payload={"chapter_id": str(chapter.id)},
                render_id=render.id,
                chapter_id=chapter.id,
            ),
            Job(kind=JobKind.PARSE_BOOK, payload={"book_id": str(book.id)}),  # not tied
            Lexicon(book_id=book.id, term="TP.", spoken="thành phố"),
            Lexicon(book_id=None, term="v.v.", spoken="vân vân"),  # global, survives
            Bookmark(chapter_id=chapter.id, position_ms=1000),
            PlaybackProgress(
                book_id=book.id,
                render_id=render.id,
                chapter_id=chapter.id,
                position_ms=1000,
                updated_at=func.now(),
            ),
            EtaSample(render_id=render.id, chapter_id=chapter.id, predicted_s=10, actual_s=12),
            SegmentFailure(render_id=render.id, segment_key="k", chapter_id=chapter.id),
        ]
    )
    await s.flush()
    return {"book": book, "voice": voice, "chapter": chapter, "render": render}


async def test_server_defaults(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(db_sessionmaker) as s:
        seeded = await _seed(s)
        book: Book = seeded["book"]
        await s.refresh(book)
        job = (await s.execute(select(Job).where(Job.chapter_id.is_not(None)))).scalar_one()

    assert isinstance(book.id, uuid.UUID)
    assert book.language == "vi"
    assert book.created_at is not None and book.updated_at is not None
    assert job.status is JobStatus.QUEUED
    assert (job.priority, job.attempts) == (100, 0)
    assert job.run_after is not None


@pytest.mark.parametrize(
    ("table", "column"),
    [(table, col) for table, col, _ in ENUM_CHECKS],
)
async def test_check_constraints_reject_bad_values(
    db_sessionmaker: async_sessionmaker[AsyncSession], table: str, column: str
) -> None:
    async with session_scope(db_sessionmaker) as s:
        await _seed(s)

    # Raw SQL: the ORM type would already refuse a non-member value in Python.
    with pytest.raises(IntegrityError, match=f"ck_{table}_{column}"):
        async with session_scope(db_sessionmaker) as s:
            await s.execute(text(f"UPDATE {table} SET {column} = 'bogus'"))


async def test_delete_book_cascades(db_sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with session_scope(db_sessionmaker) as s:
        seeded = await _seed(s)
        book_id = seeded["book"].id

    async with session_scope(db_sessionmaker) as s:
        await s.execute(text("DELETE FROM books WHERE id = :id"), {"id": book_id})

    async def count(s: AsyncSession, model: type[Base]) -> int:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()

    async with session_scope(db_sessionmaker) as s:
        for model in (
            Book,
            Chapter,
            Segment,
            Render,
            ChapterAudio,
            Bookmark,
            PlaybackProgress,
            EtaSample,
            SegmentFailure,
        ):
            assert await count(s, model) == 0, model.__tablename__
        # Only the job tied to the book's render/chapter is gone.
        assert (await s.execute(select(Job.kind))).scalars().all() == [JobKind.PARSE_BOOK]
        assert (await s.execute(select(Lexicon.term))).scalars().all() == ["v.v."]
        assert await count(s, Voice) == 1


async def test_one_default_render_per_book(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_scope(db_sessionmaker) as s:
        seeded = await _seed(s)
        book_id, voice_id = seeded["book"].id, seeded["voice"].id

    def render(is_default: bool) -> Render:
        return Render(
            book_id=book_id,
            voice_id=voice_id,
            engine="vieneu",
            engine_version="3",
            is_default=is_default,
        )

    async with session_scope(db_sessionmaker) as s:
        s.add_all([render(True), render(False)])  # the seeded render is not default

    with pytest.raises(IntegrityError, match="uq_renders_book_id_is_default"):
        async with session_scope(db_sessionmaker) as s:
            s.add(render(True))


async def _device_columns(url: str) -> set[str]:
    engine = make_engine(url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'devices'"
                )
            )
            return set(rows.scalars())
    finally:
        await engine.dispose()


async def test_0002_refresh_expires_at(empty_db_url: str) -> None:
    """0002 adds devices.refresh_expires_at (backfilled for existing rows) and drops it again."""
    cfg = alembic_config(empty_db_url)
    await asyncio.to_thread(command.upgrade, cfg, "0001")
    assert "refresh_expires_at" not in await _device_columns(empty_db_url)

    engine = make_engine(empty_db_url)
    try:
        async with engine.begin() as conn:
            user_id = (
                await conn.execute(
                    text(
                        "INSERT INTO users (username, password_hash) VALUES ('u', 'h') RETURNING id"
                    )
                )
            ).scalar_one()
            await conn.execute(
                text("INSERT INTO devices (user_id, refresh_hash) VALUES (:u, 'x')"), {"u": user_id}
            )

        await asyncio.to_thread(command.upgrade, cfg, "0002")
        async with engine.connect() as conn:
            backfilled = (
                await conn.execute(text("SELECT refresh_expires_at IS NOT NULL FROM devices"))
            ).scalar_one()
            assert backfilled
            default = (
                await conn.execute(
                    text(
                        "SELECT column_default FROM information_schema.columns "
                        "WHERE table_name = 'devices' AND column_name = 'refresh_expires_at'"
                    )
                )
            ).scalar_one()
            assert default is None
    finally:
        await engine.dispose()

    await asyncio.to_thread(command.downgrade, cfg, "0001")
    assert "refresh_expires_at" not in await _device_columns(empty_db_url)


async def test_0003_eta_columns_up_and_down(empty_db_url: str) -> None:
    """0003 adds the G5 stamps to chapter_audio; downgrading to 0002 removes them."""
    cfg = alembic_config(empty_db_url)

    async def columns() -> set[str]:
        engine = make_engine(empty_db_url)
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'chapter_audio'"
                    )
                )
                return set(rows.scalars())
        finally:
            await engine.dispose()

    stamps = {"synth_started_at", "eta_predicted_at"}
    await asyncio.to_thread(command.upgrade, cfg, "0003")
    assert stamps <= await columns()
    await asyncio.to_thread(command.downgrade, cfg, "0002")
    assert not stamps & await columns()
    await asyncio.to_thread(command.upgrade, cfg, "head")
    assert stamps <= await columns()


async def _scalar(url: str, sql: str) -> Any:
    engine = make_engine(url)
    try:
        async with engine.begin() as conn:
            return (await conn.execute(text(sql))).scalar()
    finally:
        await engine.dispose()


async def test_0004_totp_last_step_up_and_down(empty_db_url: str) -> None:
    cfg = alembic_config(empty_db_url)
    exists = (
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = 'totp_last_step'"
    )
    await asyncio.to_thread(command.upgrade, cfg, "0004")
    assert await _scalar(empty_db_url, exists) == 1
    await asyncio.to_thread(command.downgrade, cfg, "0003")
    assert await _scalar(empty_db_url, exists) == 0
    await asyncio.to_thread(command.upgrade, cfg, "head")
    assert await _scalar(empty_db_url, exists) == 1


async def test_0005_resegment_job_kind_up_and_down(empty_db_url: str) -> None:
    """0005 allows ``resegment_book`` jobs; downgrading drops queued ones, then forbids them."""
    cfg = alembic_config(empty_db_url)
    insert_job = (
        "INSERT INTO jobs (kind, payload) VALUES ('resegment_book', '{}'::jsonb) RETURNING id"
    )
    await asyncio.to_thread(command.upgrade, cfg, "0005")
    assert await _scalar(empty_db_url, insert_job) is not None
    await asyncio.to_thread(command.downgrade, cfg, "0004")
    assert await _scalar(empty_db_url, "SELECT count(*) FROM jobs") == 0
    with pytest.raises(IntegrityError):
        await _scalar(empty_db_url, insert_job)
    await asyncio.to_thread(command.upgrade, cfg, "head")
    assert await _scalar(empty_db_url, insert_job) is not None
