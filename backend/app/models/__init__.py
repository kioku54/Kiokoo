"""SQLAlchemy models. Importing this package registers every table on ``Base.metadata``."""

from app.models.accounts import Device, LoginAttempt, User
from app.models.base import Base, StrEnumText, enum_check
from app.models.books import Book, Chapter, Lexicon, Segment
from app.models.enums import (
    BookFormat,
    BookStatus,
    ChapterAudioStatus,
    JobKind,
    JobStatus,
    SegmentKind,
    VoiceKind,
)
from app.models.jobs import Job
from app.models.listening import Bookmark, PlaybackProgress
from app.models.ops import EtaSample, SegmentFailure, Setting
from app.models.renders import ChapterAudio, EngineStats, Render
from app.models.voices import Voice

__all__ = [
    "Base",
    "Book",
    "BookFormat",
    "BookStatus",
    "Bookmark",
    "Chapter",
    "ChapterAudio",
    "ChapterAudioStatus",
    "Device",
    "EngineStats",
    "EtaSample",
    "Job",
    "JobKind",
    "JobStatus",
    "Lexicon",
    "LoginAttempt",
    "PlaybackProgress",
    "Render",
    "Segment",
    "SegmentFailure",
    "SegmentKind",
    "Setting",
    "StrEnumText",
    "User",
    "Voice",
    "VoiceKind",
    "enum_check",
]
