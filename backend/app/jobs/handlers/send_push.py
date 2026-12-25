"""``send_push``: notify the app that a chapter (or the whole book) is ready (A§9.1, SD§6).

Payload ``{"book_id", "render_id", "chapter_id", "chapter_idx", "milestone"}`` from
``assemble_chapter``; ``milestone`` is ``"first_chapter"``, ``"book_done"`` or null.

Every active device (not revoked) with a push token gets the data push; a visible
notification is added according to the ``notifications`` setting (G6). Tokens FCM reports as
invalid are removed from ``devices``. Any other send failure fails the attempt after every
device was tried, so the job is retried: a retry sends again to devices that already got the
push (the app just re-syncs on a duplicate data push; a duplicate visible notification
replaces the first through its per-book collapse key).
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select, update

from app.core.logging import get_logger
from app.core.settings_store import get_notification_prefs
from app.jobs.queue import PermanentJobError
from app.jobs.registry import JobContext, register
from app.models import Book, Chapter, Device, JobKind
from app.push.fcm import get_push_sender, short_token
from app.push.messages import ChapterPush, Milestone, push_data, visible_notification

log = get_logger(__name__)

MILESTONES: dict[str | None, Milestone | None] = {
    None: None,
    "first_chapter": "first_chapter",
    "book_done": "book_done",
}


class PushDeliveryError(Exception):
    """FCM failed for some devices for a reason other than an invalid token (retryable)."""


@dataclass(frozen=True)
class _Target:
    device_id: uuid.UUID
    token: str


def _parse_payload(payload: dict[str, object]) -> tuple[uuid.UUID, uuid.UUID, Milestone | None]:
    try:
        render_id = uuid.UUID(str(payload["render_id"]))
        chapter_id = uuid.UUID(str(payload["chapter_id"]))
        milestone = MILESTONES[payload.get("milestone")]  # pyright: ignore[reportArgumentType]
    except (KeyError, ValueError, TypeError) as exc:
        raise PermanentJobError(f"invalid send_push payload {payload!r}") from exc
    return render_id, chapter_id, milestone


@register(JobKind.SEND_PUSH)
async def send_push(ctx: JobContext) -> None:
    render_id, chapter_id, milestone = _parse_payload(ctx.job.payload or {})

    async with ctx.sessionmaker() as session:
        row = (
            await session.execute(
                select(Book.id, Book.title, Chapter.idx, Chapter.title)
                .join(Chapter, Chapter.book_id == Book.id)
                .where(Chapter.id == chapter_id)
            )
        ).one_or_none()
        if row is None:  # book deleted since the chapter finished
            log.info("push.skipped_missing_chapter", chapter_id=str(chapter_id))
            return
        prefs = await get_notification_prefs(session)
        targets = [
            _Target(device_id, token)
            for device_id, token in await session.execute(
                select(Device.id, Device.push_token).where(
                    Device.push_token.is_not(None), Device.revoked_at.is_(None)
                )
            )
            if token
        ]

    book_id, book_title, chapter_idx, chapter_title = row
    push = ChapterPush(
        book_id=book_id,
        render_id=render_id,
        chapter_id=chapter_id,
        chapter_idx=chapter_idx,
        milestone=milestone,
        book_title=book_title,
        chapter_title=chapter_title,
    )
    data = push_data(push)
    notification = visible_notification(push, prefs)
    sender = get_push_sender(ctx.settings)

    invalid: list[_Target] = []
    errors: list[str] = []
    for target in targets:
        result = await sender.send(target.token, data=data, notification=notification)
        if result.invalid_token:
            invalid.append(target)
        elif not result.ok:
            errors.append(f"{short_token(target.token)} {result.error}")

    if invalid:
        await _clear_tokens(ctx, invalid)
    log.info(
        "push.sent",
        type=data["type"],
        chapter_id=data["chapter_id"],
        visible=notification is not None,
        devices=len(targets),
        invalid=len(invalid),
        failed=len(errors),
    )
    if errors:
        raise PushDeliveryError(f"{len(errors)} of {len(targets)} pushes failed: {errors}")


async def _clear_tokens(ctx: JobContext, targets: list[_Target]) -> None:
    async with ctx.sessionmaker() as session, session.begin():
        for target in targets:
            # Only if unchanged: the app may have registered a fresh token meanwhile.
            await session.execute(
                update(Device)
                .where(Device.id == target.device_id, Device.push_token == target.token)
                .values(push_token=None)
            )
    log.info("push.tokens_cleared", devices=[str(t.device_id) for t in targets])
