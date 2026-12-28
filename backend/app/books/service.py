"""Books: upload (init / uploaded), library queries, metadata edits, cover, confirm, delete and
the Processing screen actions (architecture Part I §3 stage 1, §3.1, §6, §9.1; Part II §6, §7).

All database writes happen in the caller's transaction. Object storage calls run in threads.
"""

import asyncio
import base64
import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import ColumnElement, and_, any_, delete, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.books.resegment import ResegmentError, ResegmentResult, resegment_book
from app.core import events
from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    InvalidError,
    NotFoundError,
    TooLargeError,
    UnsupportedMediaError,
)
from app.core.events import EventType
from app.core.logging import get_logger
from app.core.states import transition
from app.core.storage import Storage
from app.ingest.metadata import process_cover
from app.ingest.sniff import looks_like_text
from app.jobs import priority, queue
from app.models import (
    Book,
    BookFormat,
    BookStatus,
    Chapter,
    ChapterAudio,
    ChapterAudioStatus,
    Job,
    JobKind,
    JobStatus,
    PlaybackProgress,
    Render,
    Segment,
    SegmentKind,
    Voice,
)
from app.render import service as renders

log = get_logger(__name__)

EPUB_CONTENT_TYPE = "application/epub+zip"
ZIP_MAGIC = b"PK\x03\x04"  # an EPUB is a ZIP; parse_book does the full format check
SUPPORTED_EXTENSIONS = {
    ".epub": BookFormat.EPUB,
    ".pdf": BookFormat.PDF,
    ".txt": BookFormat.TXT,
    ".text": BookFormat.TXT,
}
CONTENT_TYPES = {
    BookFormat.EPUB: EPUB_CONTENT_TYPE,
    BookFormat.PDF: "application/pdf",
    BookFormat.TXT: "text/plain",
}
# Used when the file name has no known extension (e.g. a picker returning a bare name).
FORMATS_BY_CONTENT_TYPE = {
    EPUB_CONTENT_TYPE: BookFormat.EPUB,
    "application/pdf": BookFormat.PDF,
    "application/x-pdf": BookFormat.PDF,
    "text/plain": BookFormat.TXT,
}
_FORMAT_NAMES = {BookFormat.EPUB: "an EPUB", BookFormat.PDF: "a PDF", BookFormat.TXT: "a text file"}
# Bytes read back from the stored object to check it is of the declared format.
MAGIC_PROBE_BYTES = 4096
# Fields whose change alters the spoken audio (language, and the intro "{title}, {authors}").
EDITABLE_FIELDS = (
    "title",
    "authors",
    "language",
    "series",
    "series_index",
    "description",
    "publisher",
    "published_year",
    "isbn",
    "tags",
    "spoken_title",
)


def source_key(book_id: uuid.UUID, book_format: BookFormat = BookFormat.EPUB) -> str:
    return f"books/{book_id}/source.{book_format.value}"


def book_format_of(filename: str, content_type: str | None) -> BookFormat | None:
    """Declared format: the file extension, else the content type the client sent."""
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if suffix in SUPPORTED_EXTENSIONS:
        return SUPPORTED_EXTENSIONS[suffix]
    if content_type:
        return FORMATS_BY_CONTENT_TYPE.get(content_type.split(";")[0].strip().lower())
    return None


def magic_matches(book_format: BookFormat, head: bytes) -> bool:
    """Cheap check of the first bytes of an upload (parse_book does the full check)."""
    match book_format:
        case BookFormat.EPUB:
            return head.startswith(ZIP_MAGIC)
        case BookFormat.PDF:
            return b"%PDF-" in head[:1024]
        case BookFormat.TXT:
            return not head.startswith(ZIP_MAGIC) and looks_like_text(head)


def custom_cover_key(book_id: uuid.UUID, jpeg: bytes) -> str:
    """Uploaded covers are content-addressed, so clients can cache a cover URL's object."""
    return f"books/{book_id}/cover-{hashlib.sha256(jpeg).hexdigest()[:8]}.jpg"


def _is_custom_cover(book_id: uuid.UUID, key: str) -> bool:
    return key.startswith(f"books/{book_id}/cover-") and key.endswith(".jpg")


def _sha256_b64(sha256_hex: str) -> str:
    return base64.b64encode(bytes.fromhex(sha256_hex)).decode()


async def get_book(session: AsyncSession, book_id: uuid.UUID, *, lock: bool = False) -> Book:
    stmt = select(Book).where(Book.id == book_id)
    if lock:
        stmt = stmt.with_for_update()
    book = await session.scalar(stmt)
    if book is None:
        raise NotFoundError("book not found")
    return book


def cover_url(storage: Storage, settings: Settings, book: Book) -> str | None:
    return storage.presign_get(book.cover_key, settings.presign_ttl_s) if book.cover_key else None


# ---- Upload (stage 1) -------------------------------------------------------------------------


@dataclass(frozen=True)
class UploadTarget:
    url: str
    headers: dict[str, str]
    expires_at: datetime


@dataclass(frozen=True)
class InitResult:
    book: Book
    created: bool
    upload: UploadTarget | None


def _upload_target(storage: Storage, settings: Settings, book: Book) -> UploadTarget:
    checksum = _sha256_b64(book.source_sha)
    content_type = CONTENT_TYPES[book.format]
    url = storage.presign_put(
        book.source_key,
        expires=settings.presign_ttl_s,
        content_type=content_type,
        checksum_sha256_b64=checksum,
    )
    return UploadTarget(
        url=url,
        headers={"x-amz-checksum-sha256": checksum, "Content-Type": content_type},
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.presign_ttl_s),
    )


async def init_upload(
    session: AsyncSession,
    storage: Storage,
    settings: Settings,
    *,
    sha256_hex: str,
    filename: str,
    size_bytes: int,
    content_type: str | None = None,
) -> InitResult:
    """Dedupe by ``source_sha``, else create the book in ``uploading`` with a presigned PUT.

    A duplicate still in ``uploading`` (e.g. the app restarted mid-upload) gets a fresh URL.
    """
    if size_bytes > settings.max_upload_bytes:
        raise TooLargeError(f"the file is larger than {settings.max_upload_bytes} bytes")
    name = PurePosixPath(filename.replace("\\", "/"))
    book_format = book_format_of(filename, content_type)
    if book_format is None:
        raise UnsupportedMediaError("only EPUB, PDF and TXT files are supported")
    sha = sha256_hex.lower()

    book_id = uuid.uuid4()
    stmt = (
        pg_insert(Book)
        .values(
            id=book_id,
            status=BookStatus.UPLOADING,
            source_key=source_key(book_id, book_format),
            source_sha=sha,
            size_bytes=size_bytes,
            format=book_format,
            title=(name.stem if name.suffix.lower() in SUPPORTED_EXTENSIONS else name.name).strip()
            or name.name,
        )
        .on_conflict_do_nothing(index_elements=[Book.source_sha])
        .returning(Book)
    )
    created = (await session.execute(stmt)).scalar_one_or_none()
    if created is not None:
        log.info("books.init", book_id=str(book_id), size_bytes=size_bytes)
        return InitResult(created, True, _upload_target(storage, settings, created))
    existing = await session.scalar(select(Book).where(Book.source_sha == sha))
    assert existing is not None
    upload = (
        _upload_target(storage, settings, existing)
        if existing.status == BookStatus.UPLOADING
        else None
    )
    return InitResult(existing, False, upload)


class UploadRejectedError(InvalidError):
    """The uploaded object is wrong: it was deleted and the book is ``failed``. The caller must
    commit before propagating this error, so that state persists."""

    def __init__(self, reason: str) -> None:
        super().__init__("upload_invalid", reason)


async def complete_upload(session: AsyncSession, storage: Storage, book_id: uuid.UUID) -> Book:
    """``POST /books/{id}/uploaded``: verify the object (size, sha256, magic bytes), then
    ``uploading -> uploaded`` and a ``parse_book`` job (G2)."""
    book = await get_book(session, book_id, lock=True)
    if book.status != BookStatus.UPLOADING:
        raise ConflictError("invalid_state", f"the book is {book.status}, not uploading")
    head = await asyncio.to_thread(storage.head, book.source_key, checksum=True)
    if head is None:
        raise ConflictError("upload_missing", "the file has not been uploaded")

    reason: str | None = None
    if head.get("ContentLength") != book.size_bytes:
        reason = "The uploaded file size does not match."
    elif head.get("ChecksumSHA256") != _sha256_b64(book.source_sha):
        reason = "The uploaded file does not match its checksum."
    else:
        head_bytes = await asyncio.to_thread(
            storage.get_range, book.source_key, 0, MAGIC_PROBE_BYTES - 1
        )
        if not magic_matches(book.format, head_bytes):
            reason = f"The uploaded file is not {_FORMAT_NAMES[book.format]}."
    if reason is not None:
        await asyncio.to_thread(storage.delete_keys, [book.source_key])
        await transition(session, Book, book_id, BookStatus.FAILED)
        await events.notify(
            session,
            EventType.BOOK_FAILED,
            {"book_id": str(book_id), "reason": reason, "code": "upload_invalid"},
        )
        log.warning("books.upload_rejected", book_id=str(book_id), reason=reason)
        raise UploadRejectedError(reason)

    book = await transition(session, Book, book_id, BookStatus.UPLOADED)
    await queue.enqueue(
        session, JobKind.PARSE_BOOK, {"book_id": str(book_id)}, priority=priority.PARSE_BOOK
    )
    return book


# ---- Library ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class LibraryEntry:
    book: Book
    default_render_id: uuid.UUID | None
    chapters_total: int
    chapters_done: int
    progress: PlaybackProgress | None


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _render_counts() -> Any:
    done = func.count().filter(ChapterAudio.status == ChapterAudioStatus.DONE)
    return (
        select(
            ChapterAudio.render_id,
            func.count().label("total"),
            done.label("done"),
        )
        .group_by(ChapterAudio.render_id)
        .subquery()
    )


async def list_books(
    session: AsyncSession,
    *,
    q: str | None = None,
    status: BookStatus | None = None,
    author: str | None = None,
    series: str | None = None,
    tag: str | None = None,
) -> list[LibraryEntry]:
    """The library, most recently listened first, then most recently added."""
    counts = _render_counts()
    stmt = (
        select(Book, Render.id, counts.c.total, counts.c.done, PlaybackProgress)
        .outerjoin(Render, and_(Render.book_id == Book.id, Render.is_default))
        .outerjoin(counts, counts.c.render_id == Render.id)
        .outerjoin(PlaybackProgress, PlaybackProgress.book_id == Book.id)
        .order_by(PlaybackProgress.updated_at.desc().nulls_last(), Book.created_at.desc(), Book.id)
    )
    filters: list[ColumnElement[bool]] = []
    if q:
        pattern = _like(q)
        filters.append(
            or_(
                Book.title.ilike(pattern, escape="\\"),
                func.array_to_string(Book.authors, " ").ilike(pattern, escape="\\"),
            )
        )
    if status is not None:
        filters.append(Book.status == status)
    if author:
        filters.append(literal(author) == any_(Book.authors))
    if series:
        filters.append(Book.series == series)
    if tag:
        filters.append(literal(tag) == any_(Book.tags))
    rows = (await session.execute(stmt.where(*filters))).all()
    return [
        LibraryEntry(book, render_id, total or 0, done or 0, progress)
        for book, render_id, total, done, progress in rows
    ]


@dataclass(frozen=True)
class ChapterEntry:
    chapter: Chapter
    audio: ChapterAudio | None  # of the default render


@dataclass(frozen=True)
class RenderEntry:
    render: Render
    voice_name: str


@dataclass(frozen=True)
class BookDetail:
    book: Book
    chapters: list[ChapterEntry]
    renders: list[RenderEntry]
    default_render_id: uuid.UUID | None
    tts_chars: int  # characters a render of the whole book sends to the TTS engine


def estimated_tts_credits(settings: Settings, tts_chars: int) -> dict[str, float]:
    """Provider credits a full render would cost, per available engine (an upper bound:
    segments already in the audio cache are not billed again)."""
    return {
        engine: round(tts_chars * settings.tts_credits_per_char.get(engine, 0.0), 1)
        for engine in sorted(settings.tts_engine_versions)
    }


async def book_detail(session: AsyncSession, book_id: uuid.UUID) -> BookDetail:
    book = await get_book(session, book_id)
    render_rows = (
        await session.execute(
            select(Render, Voice.name)
            .join(Voice, Voice.id == Render.voice_id)
            .where(Render.book_id == book_id)
            .order_by(Render.created_at)
        )
    ).all()
    default_id = next((r.id for r, _ in render_rows if r.is_default), None)
    chapter_rows = (
        await session.execute(
            select(Chapter, ChapterAudio)
            .outerjoin(
                ChapterAudio,
                and_(ChapterAudio.chapter_id == Chapter.id, ChapterAudio.render_id == default_id),
            )
            .where(Chapter.book_id == book_id)
            .order_by(Chapter.idx)
        )
    ).all()
    tts_chars = await session.scalar(
        select(func.coalesce(func.sum(func.length(Segment.text_tts)), 0))
        .join(Chapter, Chapter.id == Segment.chapter_id)
        .where(Chapter.book_id == book_id)
    )
    return BookDetail(
        book=book,
        chapters=[ChapterEntry(c, a) for c, a in chapter_rows],
        renders=[RenderEntry(r, name) for r, name in render_rows],
        default_render_id=default_id,
        tts_chars=int(tts_chars or 0),
    )


# ---- Text preview before confirm (M3.3) -------------------------------------------------------


@dataclass(frozen=True)
class ChapterPreview:
    chapter: Chapter
    text: str  # paragraphs separated by "\n"
    truncated: bool


async def book_preview(
    session: AsyncSession, book_id: uuid.UUID, max_chars: int
) -> list[ChapterPreview]:
    """The first ``max_chars`` characters of every chapter's display text (no spoken intro),
    so the user can check a PDF/TXT extraction before confirming. Only the sentences needed
    are read: a running sum per chapter stops at the limit."""
    await get_book(session, book_id)
    length = func.length(Segment.text_display)
    ranked = (
        select(
            Segment.chapter_id,
            Segment.idx,
            Segment.para_idx,
            Segment.text_display,
            (
                func.sum(length).over(partition_by=Segment.chapter_id, order_by=Segment.idx)
                - length
            ).label("before"),
            func.count().over(partition_by=Segment.chapter_id).label("total"),
        )
        .join(Chapter, Chapter.id == Segment.chapter_id)
        .where(
            Chapter.book_id == book_id,
            Segment.kind != SegmentKind.INTRO,
            Segment.text_display != "",
        )
        .subquery()
    )
    rows = (
        await session.execute(
            select(ranked.c.chapter_id, ranked.c.para_idx, ranked.c.text_display, ranked.c.total)
            .where(ranked.c.before <= max_chars)
            .order_by(ranked.c.chapter_id, ranked.c.idx)
        )
    ).all()
    by_chapter: dict[uuid.UUID, list[tuple[int, str]]] = {}
    totals: dict[uuid.UUID, int] = {}
    for chapter_id, para_idx, text, total in rows:
        by_chapter.setdefault(chapter_id, []).append((para_idx, text))
        totals[chapter_id] = total
    chapters = (
        await session.scalars(
            select(Chapter).where(Chapter.book_id == book_id).order_by(Chapter.idx)
        )
    ).all()
    previews: list[ChapterPreview] = []
    for chapter in chapters:
        text = ""
        last_para: int | None = None
        for para_idx, sentence in by_chapter.get(chapter.id, []):
            sep = "" if not text else (" " if para_idx == last_para else "\n")
            text += sep + sentence
            last_para = para_idx
        shown = by_chapter.get(chapter.id, [])
        truncated = len(text) > max_chars or len(shown) < totals.get(chapter.id, 0)
        if len(text) > max_chars:
            cut = text.rfind(" ", 0, max_chars)
            text = text[: cut if cut > max_chars // 2 else max_chars].rstrip() + "…"
        previews.append(ChapterPreview(chapter, text, truncated))
    return previews


# ---- Metadata, cover, confirm, delete ---------------------------------------------------------


def _spoken_inputs(book: Book) -> tuple[str, tuple[str, ...], str]:
    """What the audio depends on: language and the intro (spoken title, else title; authors)."""
    return (book.language, tuple(book.authors), book.spoken_title or book.title)


async def update_book(
    session: AsyncSession,
    storage: Storage,
    settings: Settings,
    book_id: uuid.UUID,
    changes: Mapping[str, Any],
) -> tuple[Book, ResegmentResult | None]:
    """Apply metadata edits. If the spoken inputs changed and the book has segments (``review``
    or ``ready``), its segments are recomputed and changed ``done`` chapters become ``stale``."""
    book = await get_book(session, book_id, lock=True)
    before = _spoken_inputs(book)
    for name, value in changes.items():
        if name not in EDITABLE_FIELDS:
            raise ValueError(f"{name} is not editable")
        setattr(book, name, value)
    await session.flush()
    resegmented: ResegmentResult | None = None
    if _spoken_inputs(book) != before and book.status in (BookStatus.REVIEW, BookStatus.READY):
        try:
            resegmented = await resegment_book(session, storage, settings, book_id)
        except ResegmentError as exc:
            raise ConflictError("resegment_failed", str(exc)) from exc
    await session.refresh(book)
    return book, resegmented


async def set_cover(
    session: AsyncSession, storage: Storage, settings: Settings, book_id: uuid.UUID, data: bytes
) -> Book:
    """Store an uploaded cover (re-encoded as JPEG <= 1200 px) and delete the previous custom
    cover in the background. Allowed once parsing is done (``review`` or ``ready``)."""
    if len(data) > settings.max_cover_bytes:
        raise TooLargeError(f"the image is larger than {settings.max_cover_bytes} bytes")
    book = await get_book(session, book_id, lock=True)
    if book.status not in (BookStatus.REVIEW, BookStatus.READY):
        raise ConflictError("invalid_state", f"the book is {book.status}")
    cover = await asyncio.to_thread(process_cover, data)
    if cover is None:
        raise InvalidError("invalid_image", "the file is not a supported image")
    key = custom_cover_key(book_id, cover.data)
    await asyncio.to_thread(storage.put_bytes, key, cover.data, cover.media_type)
    previous = book.cover_key
    book.cover_key = key
    if previous and previous != key and _is_custom_cover(book_id, previous):
        await queue.enqueue(
            session, JobKind.DELETE_OBJECTS, {"keys": [previous]}, priority=priority.MAINTENANCE
        )
    await session.flush()
    await session.refresh(book)
    return book


async def confirm_book(
    session: AsyncSession, settings: Settings, book_id: uuid.UUID, voice_id: uuid.UUID
) -> Render:
    """``review -> ready`` and the default render: chapter 1 at ``FIRST_CHAPTER``, the rest in
    the background, in book order."""
    book = await get_book(session, book_id, lock=True)
    if book.status != BookStatus.REVIEW:
        raise ConflictError("invalid_state", f"the book is {book.status}, not review")
    voice = await renders.get_voice(session, voice_id)
    renders.engine_version(settings, voice.engine)
    await transition(
        session,
        Book,
        book_id,
        BookStatus.READY,
        extra_values={"metadata_confirmed_at": func.now()},
    )
    return await renders.create_render(
        session,
        settings,
        book_id=book_id,
        voice=voice,
        is_default=True,
        priority_for=priority.new_render_chapter,
    )


def _book_jobs(book_id: uuid.UUID) -> ColumnElement[bool]:
    """Jobs of the book that are not tied to a render (``parse_book``)."""
    return Job.payload["book_id"].astext == str(book_id)


async def delete_book(session: AsyncSession, book_id: uuid.UUID) -> None:
    """Delete the book (cascades to chapters, renders, jobs of its renders, progress) and its
    objects in the background (G11). Shared segment cache entries are left to the lifecycle
    rule."""
    deleted = await session.scalar(
        delete(Book)
        .where(Book.id == book_id)
        .returning(Book.id)
        .execution_options(synchronize_session=False)
    )
    if deleted is None:
        raise NotFoundError("book not found")
    await queue.bulk_transition(
        session, _book_jobs(book_id), JobStatus.CANCELLED, [JobStatus.QUEUED]
    )
    await queue.enqueue(
        session,
        JobKind.DELETE_OBJECTS,
        {"prefixes": [f"books/{book_id}/", f"audio/{book_id}/"]},
        priority=priority.MAINTENANCE,
    )
    log.info("books.deleted", book_id=str(book_id))


# ---- Processing actions (architecture §9.1, G9) -----------------------------------------------


class ProcessingAction(StrEnum):
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"
    RETRY = "retry"
    PRIORITIZE = "prioritize"


@dataclass(frozen=True)
class ActionResult:
    action: ProcessingAction
    book_status: BookStatus | None  # None when the book was deleted
    book_deleted: bool = False
    renders_changed: int = 0
    jobs_changed: int = 0


async def _retry_book(session: AsyncSession, storage: Storage, book: Book) -> int:
    """A failed book whose source is still stored is parsed again (``failed -> uploaded``)."""
    if not await asyncio.to_thread(storage.exists, book.source_key):
        raise ConflictError("source_missing", "the file is gone; upload the book again")
    await transition(session, Book, book.id, BookStatus.UPLOADED)
    changed = len(await queue.retry_failed(session, book_id=book.id))
    active = await session.scalar(
        select(Job.id)
        .where(
            Job.kind == JobKind.PARSE_BOOK,
            _book_jobs(book.id),
            Job.status.in_(queue.ACTIVE_STATUSES),
        )
        .limit(1)
    )
    if active is None:
        await queue.enqueue(
            session, JobKind.PARSE_BOOK, {"book_id": str(book.id)}, priority=priority.PARSE_BOOK
        )
        changed += 1
    return changed


async def processing_action(
    session: AsyncSession,
    storage: Storage,
    book_id: uuid.UUID,
    action: ProcessingAction,
) -> ActionResult:
    book = await get_book(session, book_id, lock=True)
    active: Sequence[uuid.UUID] = await renders.render_ids_of_book(
        session, book_id, active_only=True
    )
    match action:
        case ProcessingAction.PAUSE | ProcessingAction.RESUME:
            paused = action == ProcessingAction.PAUSE
            changed = await queue.pause_book(session, book_id, paused)
            return ActionResult(action, book.status, renders_changed=changed)
        case ProcessingAction.CANCEL:
            if book.status != BookStatus.READY:  # nothing rendered yet: cancel = remove the book
                await delete_book(session, book_id)
                return ActionResult(action, None, book_deleted=True)
            jobs = 0
            for render_id in active:
                jobs += len(await queue.cancel_render(session, render_id))
            return ActionResult(action, book.status, renders_changed=len(active), jobs_changed=jobs)
        case ProcessingAction.RETRY:
            if book.status == BookStatus.FAILED:
                jobs = await _retry_book(session, storage, book)
                return ActionResult(action, BookStatus.UPLOADED, jobs_changed=jobs)
            jobs = len(await queue.retry_failed(session, book_id=book_id))
            for render_id in active:
                jobs += await renders.requeue_chapters(session, render_id, priority.background)
            return ActionResult(action, book.status, jobs_changed=jobs)
        case ProcessingAction.PRIORITIZE:
            jobs = 0
            for render_id in active:
                jobs += await queue.reprioritize(
                    session,
                    render_id=render_id,
                    priority=priority.PRIORITIZE_BOOK,
                    kinds=[JobKind.SYNTH_CHAPTER, JobKind.ASSEMBLE_CHAPTER],
                )
            return ActionResult(action, book.status, jobs_changed=jobs)
