"""``/books``: upload, library, details, metadata, cover, confirm, delete.

See docs/diagrams/02-ingest.d2. Upload flow for the app:

1. ``POST /books/init`` with the file's sha256 (computed on the device), name and size.
   ``upload`` null: the book already exists, nothing to upload. Otherwise PUT the file to
   ``upload.url`` with exactly ``upload.headers`` (MinIO rejects a body whose sha256 differs).
2. ``POST /books/{id}/uploaded``. 422 ``upload_invalid``: the book is now ``failed``.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Query, Response, UploadFile, status

from app.api.deps import DbSession, SettingsDep, StorageDep
from app.api.errors import error_responses
from app.api.schemas.books import (
    BookChapter,
    BookDetail,
    BookInitRequest,
    BookInitResponse,
    BookOut,
    BookRender,
    BookUpdate,
    BookUpdateResponse,
    ConfirmRequest,
    ConfirmResponse,
    LibraryBook,
    ListeningProgress,
    RenderSummary,
    ResegmentOut,
    UploadTarget,
)
from app.auth.deps import CurrentDevice
from app.books import service
from app.core.config import Settings
from app.core.storage import Storage
from app.ingest.matter import default_selection
from app.models import Book, BookStatus

router = APIRouter(prefix="/books", tags=["books"])


def book_out(book: Book, storage: Storage, settings: Settings) -> BookOut:
    return BookOut(
        id=book.id,
        status=book.status,
        format=book.format,
        title=book.title,
        authors=list(book.authors),
        language=book.language,
        cover_url=service.cover_url(storage, settings, book),
        description=book.description,
        publisher=book.publisher,
        published_year=book.published_year,
        isbn=book.isbn,
        series=book.series,
        series_index=book.series_index,
        tags=list(book.tags),
        spoken_title=book.spoken_title,
        size_bytes=book.size_bytes,
        metadata_extracted=book.metadata_extracted,
        metadata_confirmed_at=book.metadata_confirmed_at,
        created_at=book.created_at,
        updated_at=book.updated_at,
    )


@router.post(
    "/init",
    operation_id="books_init",
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": BookInitResponse, "description": "Duplicate: the book already exists"},
        **error_responses(401, 413, 415),
    },
)
async def init_book(
    body: BookInitRequest,
    response: Response,
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
) -> BookInitResponse:
    """Start an upload. 201 with a presigned PUT for a new book (status ``uploading``); 200
    with the existing book for a known sha256 (``upload`` is null, or a fresh URL if that
    book is still ``uploading``). 413 above the size limit, 415 for non-EPUB names."""
    result = await service.init_upload(
        session,
        storage,
        settings,
        sha256_hex=body.sha256,
        filename=body.filename,
        size_bytes=body.size_bytes,
    )
    if not result.created:
        response.status_code = status.HTTP_200_OK
    upload = result.upload
    return BookInitResponse(
        book=book_out(result.book, storage, settings),
        upload=None
        if upload is None
        else UploadTarget(url=upload.url, headers=upload.headers, expires_at=upload.expires_at),
    )


@router.post(
    "/{book_id}/uploaded",
    operation_id="books_uploaded",
    responses=error_responses(401, 404, 409, 422),
)
async def uploaded(
    book_id: uuid.UUID,
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
) -> BookOut:
    """Report the upload as finished. The server checks size, sha256 and magic bytes, then
    queues parsing (status ``uploaded``). 409 ``upload_missing`` if nothing was uploaded yet;
    422 ``upload_invalid`` if the file is wrong (it is deleted and the book is ``failed``)."""
    try:
        book = await service.complete_upload(session, storage, book_id)
    except service.UploadRejectedError:
        await session.commit()  # keep the book `failed`
        raise
    return book_out(book, storage, settings)


@router.get("", operation_id="books_list", responses=error_responses(401))
async def list_books(
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
    q: Annotated[str | None, Query(max_length=200, description="Title or author")] = None,
    book_status: Annotated[BookStatus | None, Query(alias="status")] = None,
    author: str | None = None,
    series: str | None = None,
    tag: str | None = None,
) -> list[LibraryBook]:
    """The library: most recently listened first, then most recently added."""
    entries = await service.list_books(
        session, q=q, status=book_status, author=author, series=series, tag=tag
    )
    return [
        LibraryBook(
            id=e.book.id,
            title=e.book.title,
            authors=list(e.book.authors),
            cover_url=service.cover_url(storage, settings, e.book),
            status=e.book.status,
            series=e.book.series,
            series_index=e.book.series_index,
            tags=list(e.book.tags),
            created_at=e.book.created_at,
            default_render=None
            if e.default_render_id is None
            else RenderSummary(
                id=e.default_render_id,
                chapters_total=e.chapters_total,
                chapters_done=e.chapters_done,
            ),
            progress=None
            if e.progress is None
            else ListeningProgress(
                chapter_id=e.progress.chapter_id,
                position_ms=e.progress.position_ms,
                finished=e.progress.finished,
                updated_at=e.progress.updated_at,
            ),
        )
        for e in entries
    ]


@router.get("/{book_id}", operation_id="books_get", responses=error_responses(401, 404))
async def get_book(
    book_id: uuid.UUID,
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
) -> BookDetail:
    """Metadata, chapters (with the default render's audio status) and renders."""
    detail = await service.book_detail(session, book_id)
    selection = default_selection(
        [(c.chapter.title, c.chapter.char_count) for c in detail.chapters]
    )
    return BookDetail(
        **book_out(detail.book, storage, settings).model_dump(),
        default_render_id=detail.default_render_id,
        chapters=[
            BookChapter(
                id=c.chapter.id,
                idx=c.chapter.idx,
                title=c.chapter.title,
                group_title=c.chapter.group_title,
                char_count=c.chapter.char_count,
                selected=selected,
                status=c.audio.status if c.audio else None,
                duration_ms=c.audio.duration_ms if c.audio else None,
                chapter_key=c.audio.chapter_key if c.audio else None,
            )
            for c, selected in zip(detail.chapters, selection, strict=True)
        ],
        renders=[
            BookRender(
                id=r.render.id,
                voice_id=r.render.voice_id,
                voice_name=r.voice_name,
                is_default=r.render.is_default,
                paused=r.render.paused,
                cancelled=r.render.cancelled_at is not None,
            )
            for r in detail.renders
        ],
        tts_chars=detail.tts_chars,
        estimated_tts_credits=service.estimated_tts_credits(settings, detail.tts_chars),
    )


@router.patch(
    "/{book_id}", operation_id="books_update", responses=error_responses(401, 404, 409, 422)
)
async def update_book(
    book_id: uuid.UUID,
    body: BookUpdate,
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
) -> BookUpdateResponse:
    """Edit metadata. Changing the language, title/spoken title or authors recomputes the
    segments; rendered chapters whose text changed become ``stale`` and are re-rendered."""
    book, reseg = await service.update_book(session, storage, settings, book_id, body.changes())
    return BookUpdateResponse(
        book=book_out(book, storage, settings),
        resegment=None
        if reseg is None
        else ResegmentOut(
            chapters_changed=reseg.chapters_changed, chapters_stale=reseg.chapters_stale
        ),
    )


@router.put(
    "/{book_id}/cover",
    operation_id="books_set_cover",
    responses=error_responses(401, 404, 409, 413, 422),
)
async def set_cover(
    book_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="JPEG, PNG or WebP image, at most 10 MB")],
    _: CurrentDevice,
    session: DbSession,
    storage: StorageDep,
    settings: SettingsDep,
) -> BookOut:
    """Replace the cover (re-encoded as JPEG, longest side at most 1200 px)."""
    data = await file.read(settings.max_cover_bytes + 1)
    book = await service.set_cover(session, storage, settings, book_id, data)
    return book_out(book, storage, settings)


@router.post(
    "/{book_id}/confirm",
    operation_id="books_confirm",
    responses=error_responses(401, 404, 409, 422),
)
async def confirm_book(
    book_id: uuid.UUID,
    body: ConfirmRequest,
    _: CurrentDevice,
    session: DbSession,
    settings: SettingsDep,
) -> ConfirmResponse:
    """Confirm the metadata and start rendering with ``voice_id`` (``review -> ready``)."""
    render = await service.confirm_book(session, settings, book_id, body.voice_id)
    return ConfirmResponse(render_id=render.id)


@router.delete(
    "/{book_id}",
    operation_id="books_delete",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404),
)
async def delete_book(book_id: uuid.UUID, _: CurrentDevice, session: DbSession) -> None:
    """Delete the book and all its audio (files are removed in the background)."""
    await service.delete_book(session, book_id)
