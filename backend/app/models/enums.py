"""Enumerated values for status/kind text columns.

These enums are the single source of truth: models build their CHECK constraints from them,
``app.core.states`` builds the state machines from them, and a test asserts that the CHECK
constraints in the migrated database list exactly these values.
"""

from enum import StrEnum


class BookStatus(StrEnum):
    UPLOADING = "uploading"
    UPLOADED = "uploaded"
    REVIEW = "review"
    READY = "ready"
    FAILED = "failed"


class BookFormat(StrEnum):
    EPUB = "epub"
    PDF = "pdf"
    TXT = "txt"


class SegmentKind(StrEnum):
    INTRO = "intro"
    HEADING = "heading"
    BODY = "body"


class VoiceKind(StrEnum):
    PRESET = "preset"
    CLONED = "cloned"


class ChapterAudioStatus(StrEnum):
    PENDING = "pending"
    SYNTHESIZING = "synthesizing"
    ASSEMBLING = "assembling"
    DONE = "done"
    STALE = "stale"
    FAILED = "failed"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobKind(StrEnum):
    PARSE_BOOK = "parse_book"
    SYNTH_CHAPTER = "synth_chapter"
    ASSEMBLE_CHAPTER = "assemble_chapter"
    VOICE_PREVIEW = "voice_preview"
    SEND_PUSH = "send_push"
    DELETE_OBJECTS = "delete_objects"  # G11: delete a book's MinIO prefix in the background
    RESEGMENT_BOOK = "resegment_book"  # recompute a book's segments after a lexicon edit
