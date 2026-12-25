"""Initial schema: architecture §5 plus plan gaps G1, G4, G5, G6, G7, G9, G11.

Hand-reviewed. Enum-like columns are plain ``text`` guarded by CHECK constraints; the allowed
values are frozen here as literals (migrations must not import app enums), and
``tests/integration/test_migrations.py`` asserts they match ``app.models.enums``.

Revision ID: 0001
Revises:
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID_PK = sa.text("gen_random_uuid()")
NOW = sa.text("now()")
FALSE = sa.text("false")
ZERO = sa.text("0")
EMPTY_TEXT_ARRAY = sa.text("'{}'::text[]")


def _uuid_pk() -> sa.Column:
    return sa.Column("id", sa.UUID(), server_default=UUID_PK, nullable=False)


def _bigserial_pk() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False)


def _tstz(
    name: str, *, default: sa.TextClause | None = None, nullable: bool | None = None
) -> sa.Column:
    """timestamptz column; NOT NULL by default when it has a server default."""
    if nullable is None:
        nullable = default is None
    return sa.Column(name, sa.DateTime(timezone=True), server_default=default, nullable=nullable)


def _fk(column: str, target: str, *, table: str, cascade: bool = True) -> sa.ForeignKeyConstraint:
    referred = target.split(".")[0]
    return sa.ForeignKeyConstraint(
        [column],
        [target],
        name=op.f(f"fk_{table}_{column}_{referred}"),
        ondelete="CASCADE" if cascade else None,
    )


def upgrade() -> None:
    # gen_random_uuid() is built into Postgres 13+; the extension is only a fallback.
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    # ---- Accounts and devices -------------------------------------------------------------
    op.create_table(
        "users",
        _uuid_pk(),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),  # argon2id
        sa.Column("totp_secret", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
    )
    op.create_table(
        "devices",
        _uuid_pk(),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("refresh_hash", sa.Text(), nullable=False),
        sa.Column("push_token", sa.Text(), nullable=True),
        _tstz("last_seen_at"),
        _tstz("revoked_at"),
        _fk("user_id", "users.id", table="devices"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_devices")),
    )
    # G4: login rate limiting shared across uvicorn workers.
    op.create_table(
        "login_attempts",
        _bigserial_pk(),
        sa.Column("ip", postgresql.INET(), nullable=False),
        _tstz("at", default=NOW, nullable=False),
        sa.Column("success", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_login_attempts")),
    )
    op.create_index(op.f("ix_login_attempts_ip_at"), "login_attempts", ["ip", "at"])

    # ---- Books and content ----------------------------------------------------------------
    op.create_table(
        "books",
        _uuid_pk(),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("source_sha", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column(
            "authors", postgresql.ARRAY(sa.Text()), server_default=EMPTY_TEXT_ARRAY, nullable=False
        ),
        sa.Column("language", sa.Text(), server_default=sa.text("'vi'"), nullable=False),
        sa.Column("cover_key", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("publisher", sa.Text(), nullable=True),
        sa.Column("published_year", sa.Integer(), nullable=True),
        sa.Column("isbn", sa.Text(), nullable=True),
        sa.Column("series", sa.Text(), nullable=True),
        sa.Column("series_index", sa.REAL(), nullable=True),
        sa.Column(
            "tags", postgresql.ARRAY(sa.Text()), server_default=EMPTY_TEXT_ARRAY, nullable=False
        ),
        sa.Column("spoken_title", sa.Text(), nullable=True),
        sa.Column("metadata_extracted", postgresql.JSONB(), nullable=True),
        _tstz("metadata_confirmed_at"),
        _tstz("created_at", default=NOW),
        _tstz("updated_at", default=NOW),
        sa.CheckConstraint(
            "status IN ('uploading', 'uploaded', 'review', 'ready', 'failed')",
            name=op.f("ck_books_status"),
        ),
        sa.CheckConstraint("format IN ('epub', 'pdf', 'txt')", name=op.f("ck_books_format")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_books")),
        sa.UniqueConstraint("source_sha", name=op.f("uq_books_source_sha")),
    )
    op.create_table(
        "chapters",
        _uuid_pk(),
        sa.Column("book_id", sa.UUID(), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("group_title", sa.Text(), nullable=True),
        sa.Column("source_href", sa.Text(), nullable=True),
        sa.Column("char_count", sa.Integer(), nullable=True),
        _fk("book_id", "books.id", table="chapters"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chapters")),
        sa.UniqueConstraint("book_id", "idx", name=op.f("uq_chapters_book_id_idx")),
    )
    op.create_table(
        "segments",
        _bigserial_pk(),
        sa.Column("chapter_id", sa.UUID(), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("para_idx", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("text_display", sa.Text(), nullable=False),
        sa.Column("text_tts", sa.Text(), nullable=False),
        sa.Column("text_hash", sa.Text(), nullable=False),
        sa.Column("pause_after_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint("kind IN ('intro', 'heading', 'body')", name=op.f("ck_segments_kind")),
        _fk("chapter_id", "chapters.id", table="segments"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_segments")),
        sa.UniqueConstraint("chapter_id", "idx", name=op.f("uq_segments_chapter_id_idx")),
    )
    op.create_table(
        "lexicon",
        _bigserial_pk(),
        sa.Column("book_id", sa.UUID(), nullable=True),  # NULL = applies to all books
        sa.Column("term", sa.Text(), nullable=False),
        sa.Column("spoken", sa.Text(), nullable=False),
        _fk("book_id", "books.id", table="lexicon"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lexicon")),
    )
    op.create_index(op.f("ix_lexicon_book_id"), "lexicon", ["book_id"])

    # ---- Voices and renders ---------------------------------------------------------------
    op.create_table(
        "voices",
        _uuid_pk(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("engine", sa.Text(), nullable=False),
        sa.Column("ref_audio_key", sa.Text(), nullable=True),
        sa.Column("ref_transcript", sa.Text(), nullable=True),
        sa.Column(
            "params", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False
        ),
        sa.Column("consent_confirmed", sa.Boolean(), server_default=FALSE, nullable=False),
        sa.CheckConstraint("kind IN ('preset', 'cloned')", name=op.f("ck_voices_kind")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_voices")),
    )
    op.create_table(
        "renders",
        _uuid_pk(),
        sa.Column("book_id", sa.UUID(), nullable=False),
        sa.Column("voice_id", sa.UUID(), nullable=False),
        sa.Column("engine", sa.Text(), nullable=False),
        sa.Column("engine_version", sa.Text(), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=FALSE, nullable=False),
        sa.Column("paused", sa.Boolean(), server_default=FALSE, nullable=False),
        _tstz("created_at", default=NOW),
        _tstz("cancelled_at"),  # G9
        _fk("book_id", "books.id", table="renders"),
        _fk("voice_id", "voices.id", table="renders", cascade=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_renders")),
    )
    # At most one default render per book.
    op.create_index(
        op.f("uq_renders_book_id_is_default"),
        "renders",
        ["book_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "chapter_audio",
        sa.Column("render_id", sa.UUID(), nullable=False),
        sa.Column("chapter_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("done_chars", sa.Integer(), server_default=ZERO, nullable=False),
        sa.Column("total_chars", sa.Integer(), nullable=True),
        sa.Column("audio_key", sa.Text(), nullable=True),
        sa.Column("timings_key", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("chapter_key", sa.Text(), nullable=True),
        _tstz("updated_at", default=NOW),
        sa.CheckConstraint(
            "status IN ('pending', 'synthesizing', 'assembling', 'done', 'stale', 'failed')",
            name=op.f("ck_chapter_audio_status"),
        ),
        _fk("render_id", "renders.id", table="chapter_audio"),
        _fk("chapter_id", "chapters.id", table="chapter_audio"),
        sa.PrimaryKeyConstraint("render_id", "chapter_id", name=op.f("pk_chapter_audio")),
    )
    op.create_index(
        op.f("ix_chapter_audio_render_id_status"), "chapter_audio", ["render_id", "status"]
    )
    op.create_table(
        "engine_stats",
        sa.Column("engine", sa.Text(), nullable=False),
        sa.Column("voice_key", sa.Text(), nullable=False),
        sa.Column("chars_per_sec", sa.REAL(), nullable=False),  # EWMA
        sa.Column("samples", sa.Integer(), server_default=ZERO, nullable=False),
        _tstz("updated_at", default=NOW),
        sa.PrimaryKeyConstraint("engine", "voice_key", name=op.f("pk_engine_stats")),
    )

    # ---- Queue ----------------------------------------------------------------------------
    op.create_table(
        "jobs",
        _bigserial_pk(),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("render_id", sa.UUID(), nullable=True),
        sa.Column("chapter_id", sa.UUID(), nullable=True),  # G1
        sa.Column("priority", sa.Integer(), server_default=sa.text("100"), nullable=False),
        sa.Column("status", sa.Text(), server_default="queued", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=ZERO, nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        _tstz("run_after", default=NOW),
        _tstz("locked_at"),
        _tstz("heartbeat_at"),
        _tstz("created_at", default=NOW),
        sa.CheckConstraint(
            "kind IN ('parse_book', 'synth_chapter', 'assemble_chapter', 'voice_preview', "
            "'send_push', 'delete_objects')",
            name=op.f("ck_jobs_kind"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed', 'cancelled')",
            name=op.f("ck_jobs_status"),
        ),
        _fk("render_id", "renders.id", table="jobs"),
        _fk("chapter_id", "chapters.id", table="jobs"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
    )
    op.create_index(
        op.f("ix_jobs_queued_priority_created_at"),
        "jobs",
        ["priority", "created_at"],
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(op.f("ix_jobs_status_heartbeat_at"), "jobs", ["status", "heartbeat_at"])
    op.create_index(op.f("ix_jobs_render_id"), "jobs", ["render_id"])
    op.create_index(op.f("ix_jobs_chapter_id"), "jobs", ["chapter_id"])

    # ---- Listening ------------------------------------------------------------------------
    op.create_table(
        "playback_progress",
        sa.Column("book_id", sa.UUID(), nullable=False),
        sa.Column("render_id", sa.UUID(), nullable=False),
        sa.Column("chapter_id", sa.UUID(), nullable=False),
        sa.Column("position_ms", sa.Integer(), nullable=False),
        sa.Column("speed", sa.REAL(), server_default=sa.text("1.0"), nullable=False),
        sa.Column("finished", sa.Boolean(), server_default=FALSE, nullable=False),
        _tstz("updated_at", nullable=False),  # last-write-wins when syncing
        _fk("book_id", "books.id", table="playback_progress"),
        _fk("render_id", "renders.id", table="playback_progress", cascade=False),
        _fk("chapter_id", "chapters.id", table="playback_progress", cascade=False),
        sa.PrimaryKeyConstraint("book_id", name=op.f("pk_playback_progress")),
    )
    op.create_table(
        "bookmarks",
        _uuid_pk(),
        sa.Column("chapter_id", sa.UUID(), nullable=False),
        sa.Column("position_ms", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        _tstz("created_at", default=NOW),
        _fk("chapter_id", "chapters.id", table="bookmarks"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bookmarks")),
    )
    op.create_index(op.f("ix_bookmarks_chapter_id"), "bookmarks", ["chapter_id"])

    # ---- Operations (plan gaps) -----------------------------------------------------------
    # G5: ETA error samples for the p10-p90 range.
    op.create_table(
        "eta_samples",
        _bigserial_pk(),
        sa.Column("render_id", sa.UUID(), nullable=False),
        sa.Column("chapter_id", sa.UUID(), nullable=False),
        sa.Column("predicted_s", sa.REAL(), nullable=False),
        sa.Column("actual_s", sa.REAL(), nullable=False),
        _tstz("at", default=NOW),
        _fk("render_id", "renders.id", table="eta_samples"),
        _fk("chapter_id", "chapters.id", table="eta_samples"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_eta_samples")),
    )
    # G6: key/value settings.
    op.create_table(
        "settings",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        _tstz("updated_at", default=NOW),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_settings")),
    )
    # G7: segments replaced by silence after repeated failures.
    op.create_table(
        "segment_failures",
        sa.Column("render_id", sa.UUID(), nullable=False),
        sa.Column("segment_key", sa.Text(), nullable=False),
        sa.Column("chapter_id", sa.UUID(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=ZERO, nullable=False),
        _tstz("at", default=NOW),
        _fk("render_id", "renders.id", table="segment_failures"),
        _fk("chapter_id", "chapters.id", table="segment_failures"),
        sa.PrimaryKeyConstraint("render_id", "segment_key", name=op.f("pk_segment_failures")),
    )


def downgrade() -> None:
    # Reverse dependency order; dropping a table drops its indexes and constraints.
    for table in (
        "segment_failures",
        "settings",
        "eta_samples",
        "bookmarks",
        "playback_progress",
        "jobs",
        "engine_stats",
        "chapter_audio",
        "renders",
        "voices",
        "lexicon",
        "segments",
        "chapters",
        "books",
        "login_attempts",
        "devices",
        "users",
    ):
        op.drop_table(table)
    # pgcrypto is left installed: other objects may depend on it and it is harmless.
