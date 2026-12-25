"""``send_push``: notify the app that a chapter (or the whole book) is ready.

TODO(M1.11): PLACEHOLDER. Send the FCM data push (+ a visible notification per ``settings``,
G6) and drop invalid ``devices.push_token``. For now it only logs the payload
``{"book_id", "render_id", "chapter_id", "chapter_idx", "milestone"}`` and finishes;
``milestone`` is ``"first_chapter"``, ``"book_done"`` or null.
"""

from app.core.logging import get_logger
from app.jobs.registry import JobContext, register
from app.models import JobKind

log = get_logger(__name__)


@register(JobKind.SEND_PUSH)
async def send_push(ctx: JobContext) -> None:
    log.info("send_push.placeholder", payload=ctx.job.payload)  # TODO(M1.11): FCM
